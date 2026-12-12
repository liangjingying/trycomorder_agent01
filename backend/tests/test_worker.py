import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal
from app.models import Artifact, ReturnAppointment, Step, Task, ToolCall
from app.main import app
from app.services.graph_workflow import after_sales_graph, run_graph_task
from app.services.runner import run_task
from app.services.worker import PersistentWorker
from tests.conftest import wait_for_task


GOAL = "查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报"


def create_queued_task(goal: str = GOAL) -> str:
    with SessionLocal() as db:
        task = Task(goal=goal)
        db.add(task)
        db.commit()
        return task.id


def test_active_lease_cannot_be_claimed_by_another_worker():
    task_id = create_queued_task()
    first = PersistentWorker(run_graph_task, "worker-first")
    second = PersistentWorker(run_graph_task, "worker-second")

    assert first.claim_task(task_id) is True
    assert second.claim_task(task_id) is False
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.worker_id == "worker-first"
        assert task.worker_attempts == 1
    first.release_task(task_id)


def test_expired_lease_is_recovered_and_released_after_completion():
    task_id = create_queued_task()
    crashed = PersistentWorker(run_graph_task, "worker-crashed")
    assert crashed.claim_task(task_id) is True
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        task.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    recovered = PersistentWorker(run_graph_task, "worker-recovered")
    asyncio.run(recovered.execute(task_id))

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "completed"
        assert task.worker_attempts == 2
        assert task.worker_id is None
        assert task.lease_expires_at is None
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == task_id)) == 1


def test_recovery_reconciles_incomplete_write_without_creating_duplicate_appointment():
    task_id = create_queued_task("查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
    config = {"configurable": {"thread_id": task_id}}
    after_sales_graph.invoke({"task_id": task_id, "goal": GOAL.replace("SO-1002", "SO-1001")}, config=config)

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "waiting_confirmation"
        step = db.scalar(select(Step).where(Step.task_id == task_id, Step.position == 3))
        task.status = "running"
        task.confirmation_key = "recovery-confirm-0001"
        appointment = ReturnAppointment(order_id="SO-1001", tenant_id="tenant-a", reason="七天无理由退货")
        db.add(appointment)
        db.flush()
        db.add(
            ToolCall(
                task_id=task_id,
                step_id=step.id,
                tool="create_return_appointment",
                args={"order_id": "SO-1001", "reason": "七天无理由退货"},
                idempotency_key="return:SO-1001",
                status="called",
            )
        )
        db.commit()
        appointment_id = appointment.id

    recovered = PersistentWorker(run_graph_task, "worker-after-write-crash")
    asyncio.run(recovered.execute(task_id))

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "completed"
        assert task.result["appointment_id"] == appointment_id
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == task_id)) == 1
        call = db.scalar(
            select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool == "create_return_appointment")
        )
        assert call.status == "finished"
        assert call.receipt["duplicate_prevented"] is True


def test_cancellation_propagates_to_running_tool_and_stops_later_steps(client, monkeypatch):
    tool_started = threading.Event()
    release_tool = threading.Event()

    class BlockingAdapter:
        def get_order(self, tenant_id, order_id):
            tool_started.set()
            assert release_tool.wait(2)
            return {
                "id": order_id,
                "customer_name": "演示客户",
                "product": "便携式显示器",
                "amount": 1299.0,
                "status": "delivered",
                "delivered_at": None,
            }

    monkeypatch.setattr("app.services.graph_workflow.get_business_adapter", lambda: BlockingAdapter())
    response = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert response.status_code == 202
    task_id = response.json()["id"]
    try:
        assert tool_started.wait(2)
        cancelled = client.post(f"/v1/tasks/{task_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
    finally:
        release_tool.set()

    task = wait_for_task(client, task_id)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with SessionLocal() as db:
            call = db.scalar(select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool == "get_order"))
            current = db.get(Task, task_id)
            if call is not None and call.status == "cancelled" and current.worker_id is None:
                break
        time.sleep(0.01)
    assert task["status"] == "cancelled"
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        steps = list(db.scalars(select(Step).where(Step.task_id == task_id).order_by(Step.position)).all())
        assert task.worker_id is None
        assert steps[0].status == "cancelled"
        assert steps[1].status in {"completed", "cancelled"}
        assert all(step.status == "pending" for step in steps[2:])
        calls = list(db.scalars(select(ToolCall).where(ToolCall.task_id == task_id)).all())
        assert {call.tool for call in calls} <= {"get_order", "search_after_sales_policy"}
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Artifact.id))) == 0


def test_external_api_only_enqueues_and_independent_worker_executes(monkeypatch):
    monkeypatch.setattr(settings, "worker_mode", "external")
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["worker"] == {
            "mode": "external",
            "id": None,
            "running": None,
            "queue": "persistent-sqlite",
            "coordination": "database",
        }
        login = client.post("/v1/auth/token", data={"username": "operator", "password": "Demo123!"})
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        created = client.post("/v1/tasks", json={"goal": GOAL})
        assert created.status_code == 202
        task_id = created.json()["id"]
        time.sleep(0.2)
        with SessionLocal() as db:
            queued = db.get(Task, task_id)
            assert queued.status == "queued"
            assert queued.worker_attempts == 0

        external = PersistentWorker(run_task, "worker-external-test")
        asyncio.run(external.execute(task_id))
        task = wait_for_task(client, task_id)
        assert task["status"] == "completed"
        with SessionLocal() as db:
            completed = db.get(Task, task_id)
            assert completed.worker_attempts == 1
            assert completed.worker_id is None
