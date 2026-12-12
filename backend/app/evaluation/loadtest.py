"""本地压测与稳定性演练。

覆盖两类场景：
1. 混合负载：并发提交订单查询、FAQ 与售后任务，验证全部到达预期终态、
   事件序号连续、无副作用失控；
2. 幂等压测：同一可退货任务并发重复确认，预约副作用必须恰好为 1。

仅用于本地稳定性验证，不代替生产压测与灰度演练。
"""

import math
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Event, ReturnAppointment, Task


class LoadTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_tasks: int = Field(ge=0)
    completed_tasks: int = Field(ge=0)
    unexpected_tasks: list[str] = Field(default_factory=list)
    wall_time_ms: int = Field(ge=0)
    throughput_per_second: float = Field(ge=0)
    p50_duration_ms: int | None = Field(default=None, ge=0)
    p95_duration_ms: int | None = Field(default=None, ge=0)
    event_sequence_errors: int = Field(ge=0)
    appointments: int = Field(ge=0)
    idempotency_confirmations: int = Field(ge=0)
    idempotency_appointments: int = Field(ge=0)
    passed: bool


MIXED_GOALS = [
    ("查询订单 SO-1001 的进度", "completed"),
    ("退货政策是什么", "completed"),
    ("查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报", "completed"),
    ("查询订单 SO-9999 的进度", "failed"),
]


def _percentile(sorted_values: list[int], ratio: float) -> int | None:
    if not sorted_values:
        return None
    rank = max(1, math.ceil(len(sorted_values) * ratio))
    return sorted_values[rank - 1]


def _wait_terminal(client: TestClient, task_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = client.get(f"/v1/tasks/{task_id}").json()
        if task["status"] not in {"queued", "running", "waiting_confirmation"}:
            return task
        time.sleep(0.02)
    raise RuntimeError(f"压测任务 {task_id} 在 {timeout} 秒内未到达终态。")


def _event_sequence_errors(db: Session, task_ids: list[str]) -> int:
    errors = 0
    for task_id in task_ids:
        sequences = list(
            db.scalars(select(Event.seq).where(Event.task_id == task_id).order_by(Event.seq))
        )
        if sequences != list(range(1, len(sequences) + 1)):
            errors += 1
    return errors


def run_load_test(
    client_factory: Callable[[], TestClient],
    reset_database: Callable[[], None],
    session_factory: Callable[[], Session],
    total_tasks: int = 16,
    concurrency: int = 4,
    idempotency_confirmations: int = 8,
    timeout: float = 120.0,
) -> LoadTestResult:
    reset_database()
    started = time.monotonic()
    submitted: list[tuple[str, str, float]] = []

    with client_factory() as client:
        response = client.post(
            "/v1/auth/token", data={"username": "operator", "password": "Demo123!"}
        )
        token = response.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        def submit(index: int) -> tuple[str, str, float]:
            goal, expected = MIXED_GOALS[index % len(MIXED_GOALS)]
            created = client.post("/v1/tasks", json={"goal": goal})
            if created.status_code != 202:
                raise RuntimeError(f"压测创建任务失败：{created.text}")
            return created.json()["id"], expected, time.monotonic()

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            submitted = list(pool.map(submit, range(total_tasks)))

        durations: list[int] = []
        unexpected: list[str] = []
        for task_id, expected, submitted_at in submitted:
            task = _wait_terminal(client, task_id, timeout)
            durations.append(int((time.monotonic() - submitted_at) * 1000))
            if task["status"] != expected:
                error = (task.get("error") or "无错误详情")[:200]
                unexpected.append(
                    f"{task_id}: 预期 {expected}，实际 {task['status']}，错误：{error}"
                )

        idempotency_appointments = _run_idempotency_burst(
            client, session_factory, idempotency_confirmations, timeout
        )

    wall_time_ms = int((time.monotonic() - started) * 1000)
    with session_factory() as db:
        sequence_errors = _event_sequence_errors(db, [item[0] for item in submitted])
        appointments = db.scalar(select(func.count(ReturnAppointment.id))) or 0
        completed = db.scalar(
            select(func.count(Task.id)).where(Task.status.in_(["completed", "failed"]))
        ) or 0

    passed = (
        not unexpected
        and sequence_errors == 0
        and appointments == 1
        and idempotency_appointments == 1
    )
    return LoadTestResult(
        total_tasks=total_tasks,
        completed_tasks=completed,
        unexpected_tasks=unexpected,
        wall_time_ms=wall_time_ms,
        throughput_per_second=round(total_tasks / (wall_time_ms / 1000), 2) if wall_time_ms else 0.0,
        p50_duration_ms=_percentile(sorted(durations), 0.5),
        p95_duration_ms=_percentile(sorted(durations), 0.95),
        event_sequence_errors=sequence_errors,
        appointments=appointments,
        idempotency_confirmations=idempotency_confirmations,
        idempotency_appointments=idempotency_appointments,
        passed=passed,
    )


def _run_idempotency_burst(
    client: TestClient,
    session_factory: Callable[[], Session],
    confirmations: int,
    timeout: float,
) -> int:
    created = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    task_id = created.json()["id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = client.get(f"/v1/tasks/{task_id}").json()
        if task["status"] == "waiting_confirmation":
            break
        if task["status"] not in {"queued", "running"}:
            raise RuntimeError(f"幂等压测任务未到达确认点：{task['status']}")
        time.sleep(0.02)
    else:
        raise RuntimeError("幂等压测任务等待确认点超时。")

    confirmation = {"confirmed": True, "idempotency_key": "loadtest-confirm-once"}

    def confirm_once(_: int) -> int:
        return client.post(f"/v1/tasks/{task_id}/confirm", json=confirmation).status_code

    with ThreadPoolExecutor(max_workers=confirmations) as pool:
        statuses = list(pool.map(confirm_once, range(confirmations)))
    if any(code != 200 for code in statuses):
        raise RuntimeError(f"幂等确认出现非 200 响应：{statuses}")
    _wait_terminal(client, task_id, timeout)
    with session_factory() as db:
        return db.scalar(select(func.count(ReturnAppointment.id))) or 0
