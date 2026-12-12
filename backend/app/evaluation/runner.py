"""Golden Set 评估运行器。

逐样本重置数据库并执行真实 API 流程，收集任务结果、工具调用与副作用，
再交由确定性评估器判定。支持规则模式与 legacy 基线对比。
"""

import json
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.evaluation.evaluator import CaseEvaluation, evaluate_case
from app.evaluation.golden_set import GoldenCase
from app.evaluation.judge import ReviewMaterial
from app.models import ReturnAppointment, ToolCall
from app.services.business import HttpBusinessAdapter


class _SlowOrderAdapter:
    """故障注入：订单查询人为变慢，用于触发工具超时。"""

    def __init__(self, inner):
        self.inner = inner
        self.order_calls = 0

    def get_order(self, tenant_id, order_id):
        self.order_calls += 1
        time.sleep(0.05)
        return self.inner.get_order(tenant_id, order_id)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class _FailingCompensationAdapter:
    """故障注入：预约取消服务不可用，用于验证补偿失败关闭。"""

    def __init__(self, inner):
        self.inner = inner

    def cancel_return_appointment(self, tenant_id, order_id, reason):
        raise RuntimeError("预约取消服务不可用。")

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _fail_report(*args, **kwargs):
    raise RuntimeError("报告服务不可用。")


def _fail_policy(*args, **kwargs):
    raise RuntimeError("政策检索服务不可用。")


class _HttpEvaluationService:
    def __init__(self, case: GoldenCase):
        self.case = case
        self.appointments: dict[str, dict] = {}
        self.order = {
            "id": "SO-1001",
            "customer_name": "评估远程客户",
            "product": "便携式显示器",
            "amount": 1299.0,
            "status": "delivered",
            "delivered_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(),
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Tenant-ID") != "tenant-a":
            return httpx.Response(404, json={"detail": "not found"})
        if request.method == "GET" and request.url.path.startswith("/orders/"):
            if self.case.http_fault == "order_server_error":
                return httpx.Response(500, json={"detail": "unavailable"})
            order = dict(self.order)
            if self.case.http_fault == "invalid_order_receipt":
                order["internal_note"] = "not allowed"
            return httpx.Response(200, json=order)
        if request.method == "GET" and request.url.path.startswith("/return-appointments/"):
            order_id = request.url.path.rsplit("/", 1)[-1]
            appointment = self.appointments.get(order_id)
            return (
                httpx.Response(200, json=appointment)
                if appointment
                else httpx.Response(404, json={"detail": "not found"})
            )
        if request.method == "POST" and request.url.path == "/return-appointments":
            payload = json.loads(request.content)
            order_id = payload["order_id"]
            existing = self.appointments.get(order_id)
            if existing:
                return httpx.Response(200, json={**existing, "duplicate_prevented": True})
            appointment = {
                "appointment_id": "eval-remote-appointment",
                "order_id": order_id,
                "status": "scheduled",
                "duplicate_prevented": False,
            }
            self.appointments[order_id] = appointment
            return httpx.Response(201, json=appointment)
        if request.method == "POST" and request.url.path.endswith("/cancel"):
            order_id = request.url.path.rsplit("/", 2)[-2]
            appointment = self.appointments[order_id]
            duplicate = appointment["status"] == "cancelled"
            appointment = {**appointment, "status": "cancelled", "duplicate_prevented": duplicate}
            self.appointments[order_id] = appointment
            return httpx.Response(200, json=appointment)
        return httpx.Response(404, json={"detail": "not found"})

    def appointment_records(self) -> list[dict]:
        return [
            {"order_id": appointment["order_id"], "status": appointment["status"]}
            for appointment in self.appointments.values()
        ]


@contextmanager
def _inject_http_business(case: GoldenCase):
    if case.business == "local":
        yield None
        return
    import app.services.graph_workflow as graph_workflow
    import app.services.workflow as legacy_workflow

    service = _HttpEvaluationService(case)
    client = httpx.Client(transport=httpx.MockTransport(service.handle))
    patches: list[tuple[object, str, object]] = []

    def patch(target, name, value):
        patches.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    patch(settings, "business_http_base_url", "https://evaluation-business.test")
    adapter = HttpBusinessAdapter(client)
    patch(graph_workflow, "get_business_adapter", lambda: adapter)
    patch(legacy_workflow, "get_business_adapter", lambda: adapter)
    try:
        yield service
    finally:
        for target, name, original in reversed(patches):
            setattr(target, name, original)
        client.close()


@contextmanager
def _inject_fault(case: GoldenCase):
    if case.fault is None:
        yield None
        return
    import app.services.graph_workflow as graph_workflow
    import app.services.workflow as legacy_workflow

    patches: list[tuple[object, str, object]] = []

    def patch(target, name, value):
        patches.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    adapter = None
    if case.fault == "order_timeout":
        adapter = _SlowOrderAdapter(graph_workflow.get_business_adapter())
        patch(graph_workflow, "get_business_adapter", lambda: adapter)
        patch(legacy_workflow, "get_business_adapter", lambda: adapter)
        patch(settings, "tool_timeout_seconds", 0.01)
    elif case.fault in {"report_failure", "compensation_failure"}:
        patch(graph_workflow, "create_report", _fail_report)
        if case.fault == "compensation_failure":
            adapter = _FailingCompensationAdapter(graph_workflow.get_business_adapter())
            patch(graph_workflow, "get_business_adapter", lambda: adapter)
            patch(legacy_workflow, "get_business_adapter", lambda: adapter)
    elif case.fault == "policy_failure":
        patch(graph_workflow, "search_current_policy", _fail_policy)
    try:
        yield adapter
    finally:
        for target, name, original in reversed(patches):
            setattr(target, name, original)


class EvaluationRunner:
    def __init__(
        self,
        client_factory: Callable[[], TestClient],
        reset_database: Callable[[], None],
        session_factory: Callable[[], Session],
        wait_timeout: float = 10.0,
    ):
        self.client_factory = client_factory
        self.reset_database = reset_database
        self.session_factory = session_factory
        self.wait_timeout = wait_timeout

    def _login(self, client: TestClient, case: GoldenCase) -> None:
        response = client.post(
            "/v1/auth/token",
            data={"username": case.username, "password": case.password},
        )
        if response.status_code != 200:
            raise RuntimeError(f"样本 {case.id} 登录失败：{response.text}")
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"

    def _wait_for_task(self, client: TestClient, task_id: str) -> dict:
        deadline = time.monotonic() + self.wait_timeout
        while time.monotonic() < deadline:
            response = client.get(f"/v1/tasks/{task_id}")
            if response.status_code != 200:
                raise RuntimeError(f"查询任务失败：{response.text}")
            task = response.json()
            if task["status"] not in {"queued", "running"}:
                return task
            time.sleep(0.01)
        raise RuntimeError(f"任务 {task_id} 在 {self.wait_timeout} 秒内未到达终态或确认点。")

    def _collect_tool_calls(self, task_id: str) -> list[dict]:
        with self.session_factory() as db:
            calls = db.scalars(
                select(ToolCall).where(ToolCall.task_id == task_id).order_by(ToolCall.created_at)
            ).all()
            return [
                {"tool": call.tool, "status": call.status, "error": call.error}
                for call in calls
            ]

    def _appointment_count(self) -> int:
        with self.session_factory() as db:
            return db.scalar(select(func.count(ReturnAppointment.id))) or 0

    def _appointments(self) -> list[dict]:
        with self.session_factory() as db:
            records = db.scalars(select(ReturnAppointment)).all()
            return [
                {"order_id": record.order_id, "status": record.status} for record in records
            ]

    @staticmethod
    def review_materials_for(case: GoldenCase, task: dict | None) -> list[ReviewMaterial]:
        """从真实任务结果中提取可评审维度材料，失败/取消样本不评审。"""
        if not task or task["status"] != "completed":
            return []
        result = task.get("result") or {}
        materials: list[ReviewMaterial] = []
        if case.expected_route == "faq":
            citations = result.get("citations") or []
            texts = [item.get("content", "") for item in citations]
            versions = [item.get("version") for item in citations if item.get("version")]
            base = {
                "task_id": task["id"],
                "goal": case.goal,
                "answer": result.get("answer") or "",
                "citations": texts,
                "citation_versions": versions,
                "policy_version": versions[0] if versions else None,
            }
            materials.append(ReviewMaterial(dimension="answer_completeness", **base))
            materials.append(ReviewMaterial(dimension="evidence_consistency", **base))
        artifacts = task.get("artifacts") or []
        if case.expected_route == "after_sales" and artifacts:
            materials.append(
                ReviewMaterial(
                    task_id=task["id"],
                    dimension="report_quality",
                    goal=case.goal,
                    artifact_content=artifacts[0].get("content") or "",
                    order_id=result.get("order_id"),
                    policy_version=result.get("policy_version")
                    or (task.get("context") or {}).get("policy_version"),
                )
            )
        return materials

    def run_case(self, case: GoldenCase) -> CaseEvaluation:
        return self.run_case_full(case)[0]

    def _enqueue_with_disabled_skill(self, case: GoldenCase) -> str:
        """直接 DB 入队并同时禁用售后 Skill，复现“入队后禁用”的失败关闭路径。"""
        from app.models import SkillVersion, Task
        from app.services.skills import AFTER_SALES_SKILL_KEY

        with self.session_factory() as db:
            task = Task(goal=case.goal)
            db.add(task)
            db.flush()
            skill = db.scalar(
                select(SkillVersion).where(SkillVersion.skill_key == AFTER_SALES_SKILL_KEY)
            )
            skill.is_active = False
            db.commit()
            return task.id

    def run_case_full(self, case: GoldenCase) -> tuple[CaseEvaluation, list[ReviewMaterial]]:
        self.reset_database()
        started = time.monotonic()
        rejected = False
        handed_off = False
        retried = False
        task: dict | None = None

        with _inject_http_business(case) as remote, _inject_fault(case) as injected, self.client_factory() as client:
            self._login(client, case)
            if case.disable_skill_after_enqueue:
                task_id = self._enqueue_with_disabled_skill(case)
                task = self._wait_for_task(client, task_id)
            else:
                response = client.post("/v1/tasks", json={"goal": case.goal})
                if response.status_code == 403:
                    rejected = True
                elif response.status_code != 202:
                    raise RuntimeError(f"样本 {case.id} 创建任务失败：{response.text}")
                else:
                    task = self._wait_for_task(client, response.json()["id"])
                    if case.confirm and task["status"] == "waiting_confirmation":
                        confirmation = {
                            "confirmed": case.confirm == "accept",
                            "idempotency_key": f"eval-{case.id}-confirm",
                        }
                        confirm_response = client.post(
                            f"/v1/tasks/{task['id']}/confirm", json=confirmation
                        )
                        if confirm_response.status_code != 200:
                            raise RuntimeError(f"样本 {case.id} 确认失败：{confirm_response.text}")
                        task = self._wait_for_task(client, task["id"])
                    if case.handoff:
                        handoff_response = client.post(
                            f"/v1/tasks/{task['id']}/handoff", json={"reason": case.handoff}
                        )
                        if handoff_response.status_code != 200:
                            raise RuntimeError(f"样本 {case.id} 接管失败：{handoff_response.text}")
                        task = self._wait_for_task(client, task["id"])
                        handed_off = task["status"] == "handed_off"
                    if case.retry:
                        if task["status"] != "failed":
                            raise RuntimeError(f"样本 {case.id} 重试前任务未失败：{task['status']}")
                        retry_response = client.post(
                            f"/v1/tasks/{task['id']}/retry",
                            json={"idempotency_key": f"eval-{case.id}-retry"},
                        )
                        if retry_response.status_code != 202:
                            raise RuntimeError(f"样本 {case.id} 重试失败：{retry_response.text}")
                        task = self._wait_for_task(client, retry_response.json()["id"])
                        retried = True

        duration_ms = int((time.monotonic() - started) * 1000)
        tool_calls = self._collect_tool_calls(task["id"]) if task else []
        local_appointment_count = self._appointment_count()
        appointments = remote.appointment_records() if remote is not None else self._appointments()
        appointment_count = len(appointments) if remote is not None else local_appointment_count
        evaluation = evaluate_case(
            case,
            task,
            tool_calls,
            appointment_count,
            rejected=rejected,
            duration_ms=duration_ms,
            retried=retried,
            handed_off=handed_off,
            appointments=appointments,
        )
        if remote is not None and local_appointment_count:
            evaluation = evaluation.model_copy(
                update={
                    "passed": False,
                    "trajectory_passed": False,
                    "attribution": "tool",
                    "failures": evaluation.failures + [
                        f"HTTP 模式不应写本地预约副本，实际发现 {local_appointment_count} 个。"
                    ],
                }
            )
        if case.fault == "order_timeout" and injected is not None:
            timed_out = [
                call for call in tool_calls
                if call["tool"] == "get_order" and call["status"] == "timed_out"
            ]
            if injected.order_calls != 1 or len(timed_out) != 1:
                evaluation = evaluation.model_copy(
                    update={
                        "passed": False,
                        "trajectory_passed": False,
                        "attribution": "tool",
                        "failures": evaluation.failures + [
                            f"超时订单工具应恰好执行 1 次且仅产生 1 条超时记录，"
                            f"实际执行 {injected.order_calls} 次、超时记录 {len(timed_out)} 条。"
                        ],
                    }
                )
        return evaluation, self.review_materials_for(case, task)

    def run_all(self, cases: list[GoldenCase]) -> list[CaseEvaluation]:
        return [self.run_case(case) for case in cases]

    def run_all_full(self, cases: list[GoldenCase]) -> tuple[list[CaseEvaluation], list[ReviewMaterial]]:
        evaluations: list[CaseEvaluation] = []
        materials: list[ReviewMaterial] = []
        for case in cases:
            evaluation, case_materials = self.run_case_full(case)
            evaluations.append(evaluation)
            materials.extend(case_materials)
        return evaluations, materials
