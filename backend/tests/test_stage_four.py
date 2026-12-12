import time

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import mysql

from app.config import settings
from app.db import SessionLocal
from app.models import Event, ReturnAppointment, Step, Task, ToolCall
from app.services.business import BusinessError, LocalBusinessAdapter
from app.services.events import emit
from app.services.tools import ToolAuthorizationError, ToolContractError
from app.services.workflow import call_tool
from tests.test_after_sales import create_task


def create_running_step(user_id: str = "user-operator") -> tuple[str, str]:
    with SessionLocal() as db:
        task = Task(
            goal="查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报",
            status="running",
            user_id=user_id,
        )
        db.add(task)
        db.flush()
        step = Step(task_id=task.id, name="执行工具", position=0, status="running")
        db.add(step)
        db.commit()
        return task.id, step.id


def load_step(task_id: str, step_id: str) -> tuple[Task, Step]:
    db = SessionLocal()
    task = db.get(Task, task_id)
    step = db.get(Step, step_id)
    return db, task, step


def test_tool_registry_exposes_strict_schemas_and_risk_policy(client):
    response = client.get("/v1/tools")
    assert response.status_code == 200
    tools = {tool["name"]: tool for tool in response.json()}
    appointment = tools["create_return_appointment"]
    assert appointment["risk"] == "high_risk_write"
    assert appointment["retry_policy"] == "never"
    assert appointment["input_schema"]["additionalProperties"] is False
    assert set(appointment["input_schema"]["required"]) == {"order_id", "reason"}
    assert tools["get_order"]["risk"] == "read_only"
    assert tools["cancel_return_appointment"]["risk"] == "high_risk_write"
    assert tools["cancel_return_appointment"]["retry_policy"] == "safe_only"


def test_business_adapter_enforces_tenant_boundaries():
    adapter = LocalBusinessAdapter()
    with pytest.raises(BusinessError, match="不存在"):
        adapter.get_order("tenant-b", "SO-1001")
    with pytest.raises(BusinessError, match="不存在"):
        adapter.create_return_appointment("tenant-b", "SO-1001", "七天无理由退货")
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_invalid_tool_args_fail_before_execution():
    task_id, step_id = create_running_step()
    db, task, step = load_step(task_id, step_id)
    invoked = False

    def operation():
        nonlocal invoked
        invoked = True
        return {}

    with pytest.raises(ToolContractError, match="参数"):
        call_tool(db, task.id, step, "get_order", {"order_id": "SO-1001", "admin": True}, operation)
    assert invoked is False
    assert db.scalar(select(func.count(ToolCall.id))) == 0
    db.close()


def test_invalid_tool_receipt_stops_delivery():
    task_id, step_id = create_running_step()
    db, task, step = load_step(task_id, step_id)
    with pytest.raises(ToolContractError, match="回执"):
        call_tool(
            db,
            task.id,
            step,
            "get_order",
            {"order_id": "SO-1001"},
            lambda: {"id": "SO-1001", "status": "delivered"},
        )
    call = db.scalar(select(ToolCall).where(ToolCall.task_id == task.id))
    assert call.status == "failed"
    db.close()


def test_finished_idempotent_receipt_is_reused_without_reexecution():
    task_id, step_id = create_running_step()
    db, task, step = load_step(task_id, step_id)
    receipt = {"artifact_id": "artifact-once", "title": "售后周报", "duplicate_prevented": False}
    first = call_tool(
        db,
        task.id,
        step,
        "generate_after_sales_report",
        {"order_id": "SO-1001"},
        lambda: receipt,
        idempotency_key="report:test-once",
    )
    second = call_tool(
        db,
        task.id,
        step,
        "generate_after_sales_report",
        {"order_id": "SO-1001"},
        lambda: pytest.fail("幂等回执不应重复执行工具"),
        idempotency_key="report:test-once",
    )
    assert first == second
    assert db.scalar(select(func.count(ToolCall.id)).where(ToolCall.task_id == task.id)) == 1
    db.close()


def test_read_tool_timeout_marks_task_failed_without_retry(client, monkeypatch):
    class SlowAdapter:
        calls = 0

        def get_order(self, tenant_id, order_id):
            self.calls += 1
            time.sleep(0.05)
            return {
                "id": order_id,
                "customer_name": "演示客户",
                "product": "便携式显示器",
                "amount": 1299.0,
                "status": "delivered",
                "delivered_at": None,
            }

    adapter = SlowAdapter()
    monkeypatch.setattr("app.services.graph_workflow.get_business_adapter", lambda: adapter)
    monkeypatch.setattr(settings, "tool_timeout_seconds", 0.01)
    created = create_task(client, "SO-1001")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "failed"
    assert "执行超时" in task["error"]
    assert adapter.calls == 1
    with SessionLocal() as db:
        call = db.scalar(
            select(ToolCall).where(ToolCall.task_id == created["id"], ToolCall.tool == "get_order")
        )
        assert call.status == "timed_out"
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_write_timeout_checks_authoritative_appointment_before_finishing():
    with SessionLocal() as db:
        db.add(ReturnAppointment(order_id="SO-1001", tenant_id="tenant-a", reason="七天无理由退货"))
        db.commit()
    task_id, step_id = create_running_step()
    db, task, step = load_step(task_id, step_id)
    adapter = LocalBusinessAdapter()
    existing_receipt = adapter.find_return_appointment("tenant-a", "SO-1001")

    def slow_duplicate_write():
        time.sleep(0.05)
        return existing_receipt

    receipt = call_tool(
        db,
        task.id,
        step,
        "create_return_appointment",
        {"order_id": "SO-1001", "reason": "七天无理由退货"},
        slow_duplicate_write,
        idempotency_key="return:SO-1001",
        timeout_seconds=0.01,
        recover_after_timeout=lambda: adapter.find_return_appointment("tenant-a", "SO-1001"),
    )
    assert receipt["duplicate_prevented"] is True
    assert db.scalar(select(ToolCall).where(ToolCall.task_id == task.id)).status == "finished"
    assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
    db.close()


def test_revoked_read_only_role_cannot_execute_high_risk_tool():
    task_id, step_id = create_running_step(user_id="user-viewer")
    db, task, step = load_step(task_id, step_id)
    with pytest.raises(ToolAuthorizationError, match="无权"):
        call_tool(
            db,
            task.id,
            step,
            "create_return_appointment",
            {"order_id": "SO-1001", "reason": "七天无理由退货"},
            lambda: pytest.fail("越权工具不应执行"),
        )
    assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
    db.close()


def test_event_sequence_supports_dialects_without_update_returning(monkeypatch):
    with SessionLocal() as db:
        task = Task(goal="验证 MySQL 事件序号", user_id="user-operator")
        db.add(task)
        db.commit()
        monkeypatch.setattr(db.get_bind().dialect, "update_returning", False)

        first = emit(db, task.id, "RUN_STARTED")
        second = emit(db, task.id, "RUN_FINISHED")
        db.commit()

        assert (first.seq, second.seq) == (1, 2)
        assert db.get(Task, task.id).event_seq == 2
        assert list(db.scalars(select(Event.seq).where(Event.task_id == task.id).order_by(Event.seq))) == [1, 2]


def test_tool_call_locks_task_before_creating_child_rows(monkeypatch):
    task_id, step_id = create_running_step()
    db, task, step = load_step(task_id, step_id)
    original_scalar = db.scalar
    task_lock_seen = False

    def checked_scalar(statement, *args, **kwargs):
        nonlocal task_lock_seen
        if statement.column_descriptions[0]["entity"] is Task:
            sql = str(statement.compile(dialect=mysql.dialect()))
            task_lock_seen = task_lock_seen or "FOR UPDATE" in sql
        return original_scalar(statement, *args, **kwargs)

    monkeypatch.setattr(db, "scalar", checked_scalar)
    call_tool(
        db,
        task.id,
        step,
        "get_order",
        {"order_id": "SO-1001"},
        lambda: {
            "id": "SO-1001",
            "customer_name": "演示客户",
            "product": "便携式显示器",
            "amount": 1299.0,
            "status": "delivered",
            "delivered_at": None,
        },
    )
    assert task_lock_seen
    db.close()
