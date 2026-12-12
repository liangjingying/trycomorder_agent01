from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Artifact, Event, ReturnAppointment, ToolCall
from app.services import graph_workflow, workflow
from app.services.business import LocalBusinessAdapter
from tests.conftest import wait_for_task
from tests.test_after_sales import create_task


def fail_report(*args):
    raise RuntimeError("报告服务不可用。")


def test_downstream_report_failure_compensates_confirmed_appointment(client, monkeypatch):
    created = create_task(client, "SO-1001")
    monkeypatch.setattr(graph_workflow, "create_report", fail_report)
    confirmed = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "saga-confirm-0001"},
    )
    assert confirmed.status_code == 200
    task = wait_for_task(client, created["id"])

    assert task["status"] == "failed"
    assert "报告服务不可用" in task["error"]
    assert "已完成 1 项 Saga 补偿" in task["error"]
    assert task["context"]["compensations"][0]["compensation_tool"] == "cancel_return_appointment"
    with SessionLocal() as db:
        appointment = db.scalar(select(ReturnAppointment).where(ReturnAppointment.order_id == "SO-1001"))
        assert appointment.status == "cancelled"
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == created["id"])) == 0
        compensation = db.scalar(
            select(ToolCall).where(
                ToolCall.task_id == created["id"],
                ToolCall.tool == "cancel_return_appointment",
            )
        )
        assert compensation.status == "finished"
        assert compensation.receipt["status"] == "cancelled"
        assert db.scalar(
            select(Event).where(Event.task_id == created["id"], Event.type == "COMPENSATED")
        ) is not None


def test_compensation_failure_preserves_original_error_and_requires_attention(client, monkeypatch):
    class FailingCompensationAdapter(LocalBusinessAdapter):
        def cancel_return_appointment(self, tenant_id, order_id, reason):
            raise RuntimeError("预约取消服务不可用。")

    adapter = FailingCompensationAdapter()
    created = create_task(client, "SO-1001")
    monkeypatch.setattr(graph_workflow, "create_report", fail_report)
    monkeypatch.setattr(graph_workflow, "get_business_adapter", lambda: adapter)
    monkeypatch.setattr(workflow, "get_business_adapter", lambda: adapter)
    confirmed = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "saga-confirm-0002"},
    )
    assert confirmed.status_code == 200
    task = wait_for_task(client, created["id"])

    assert task["status"] == "failed"
    assert "报告服务不可用" in task["error"]
    assert "Saga 补偿失败" in task["error"]
    assert "预约取消服务不可用" in task["error"]
    assert "已完成" not in task["error"]
    with SessionLocal() as db:
        appointment = db.scalar(select(ReturnAppointment).where(ReturnAppointment.order_id == "SO-1001"))
        assert appointment.status == "scheduled"
        compensation = db.scalar(
            select(ToolCall).where(
                ToolCall.task_id == created["id"],
                ToolCall.tool == "cancel_return_appointment",
            )
        )
        assert compensation.status == "failed"
        assert db.scalar(select(func.count(Artifact.id)).where(Artifact.task_id == created["id"])) == 0
