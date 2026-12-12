import json
import threading
import time

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AuditLog, Event, ReturnAppointment, Task
from tests.conftest import wait_for_task
from tests.test_auth import create_goal, login


def parse_sse(response) -> list[tuple[int, str, dict]]:
    events = []
    for block in response.text.strip().split("\n\n"):
        seq = None
        event_type = None
        data = []
        for line in block.splitlines():
            if line.startswith("id:"):
                seq = int(line[3:].strip())
            elif line.startswith("event:"):
                event_type = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if seq is not None and event_type is not None:
            events.append((seq, event_type, json.loads("\n".join(data))))
    return events


def test_ag_ui_events_map_protocol_and_support_sequence_replay(client):
    task = create_goal(client, "SO-1001")
    response = client.get(f"/v1/tasks/{task['id']}/events", params={"format": "ag_ui"})
    assert response.status_code == 200
    events = parse_sse(response)
    assert [event[1] for event in events] == [
        "RUN_STARTED",
        "STATE_SNAPSHOT",
        "TOOL_CALL_START",
        "TOOL_CALL_END",
        "CUSTOM",
        "RUN_FINISHED",
    ]
    assert [event[0] for event in events] == list(range(1, len(events) + 1))
    assert all(isinstance(event[2]["timestamp"], int) for event in events)
    assert events[0][2]["thread_id"] == task["id"]
    assert events[0][2]["run_id"] == task["id"]
    assert events[1][2]["snapshot"]["plan"]["steps"]
    assert events[2][2]["tool_call_name"] == "get_order"
    assert events[2][2]["tool_call_id"] == events[3][2]["tool_call_id"]
    assert events[4][2]["name"] == "verified"
    assert events[-1][2]["result"]["kind"] == "order_status"

    replay = client.get(
        f"/v1/tasks/{task['id']}/events",
        params={"format": "ag_ui"},
        headers={"Last-Event-ID": "2"},
    )
    replayed = parse_sse(replay)
    assert [event[0] for event in replayed] == [3, 4, 5, 6]


def test_completed_task_exposes_measured_run_summary(client):
    task = create_goal(client, "SO-1001")
    summary = task["summary"]
    assert summary["duration_ms"] >= 0
    assert summary["tool_calls"] == 1
    assert summary["tools_finished"] == 1
    assert summary["tools_failed"] == 0
    assert summary["tools_timed_out"] == 0
    assert summary["audit_entries"] >= 2
    assert summary["last_audit_action"] == "tool.get_order"
    assert summary["worker_attempts"] >= 1
    assert summary["cost_metered"] is False
    assert summary["cost_amount"] is None
    assert summary["retry_advice"] is None


def test_failed_task_summary_has_failure_counts_and_retry_advice(client):
    task = create_goal(client, "查询订单 SO-9999 并预约退货")
    assert task["status"] == "failed"
    summary = task["summary"]
    assert summary["tools_failed"] == 1
    assert summary["retry_advice"] == "核对订单号后重新创建任务。"


def test_ag_ui_events_keep_tenant_isolation(client):
    task = create_goal(client, "SO-1001")
    login(client, "tenantb", "TenantB123!")
    response = client.get(f"/v1/tasks/{task['id']}/events", params={"format": "ag_ui"})
    assert response.status_code == 404


def test_handoff_stops_pending_steps_and_is_audited(client):
    task = create_goal(client, "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
    assert task["status"] == "waiting_confirmation"
    response = client.post(f"/v1/tasks/{task['id']}/handoff", json={"reason": "客户要求由人工专员跟进"})
    assert response.status_code == 200
    handed_off = response.json()
    assert handed_off["status"] == "handed_off"
    assert handed_off["confirmation_preview"] is None
    assert handed_off["context"]["handoff"]["display_name"] == "运营专员"
    assert handed_off["context"]["handoff"]["reason"] == "客户要求由人工专员跟进"
    assert [step["status"] for step in handed_off["steps"][3:]] == ["skipped", "skipped"]

    repeated = client.post(f"/v1/tasks/{task['id']}/handoff", json={"reason": "重复请求不重复记录"})
    assert repeated.status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
        assert db.scalar(select(func.count(Event.id)).where(Event.task_id == task["id"], Event.type == "HANDED_OFF")) == 1
        audit = db.scalar(select(AuditLog).where(AuditLog.task_id == task["id"], AuditLog.action == "task.handoff"))
        assert audit.details["reason"] == "客户要求由人工专员跟进"

    confirm = client.post(
        f"/v1/tasks/{task['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "late-confirm-0001"},
    )
    assert confirm.status_code == 409
    events = parse_sse(client.get(f"/v1/tasks/{task['id']}/events", params={"format": "ag_ui"}))
    assert events[-1][1] == "RUN_FINISHED"
    assert events[-1][2]["result"]["status"] == "handed_off"


def test_viewer_and_other_tenant_cannot_handoff_task(client):
    task = create_goal(client, "SO-1001")
    login(client, "viewer", "Viewer123!")
    assert client.post(f"/v1/tasks/{task['id']}/handoff", json={"reason": "只读角色尝试接管"}).status_code == 403
    login(client, "tenantb", "TenantB123!")
    assert client.post(f"/v1/tasks/{task['id']}/handoff", json={"reason": "其他租户尝试接管"}).status_code == 404


def test_failed_task_retry_is_linked_idempotent_and_audited(client):
    failed = create_goal(client, "查询订单 SO-9999 并预约退货")
    payload = {"idempotency_key": "retry-missing-order-0001"}
    response = client.post(f"/v1/tasks/{failed['id']}/retry", json=payload)
    assert response.status_code == 202
    replacement = response.json()
    assert replacement["id"] != failed["id"]
    assert replacement["retry_of_id"] == failed["id"]
    assert replacement["retry_attempt"] == 2
    assert replacement["goal"] == failed["goal"]

    repeated = client.post(f"/v1/tasks/{failed['id']}/retry", json=payload)
    assert repeated.status_code == 202
    assert repeated.json()["id"] == replacement["id"]
    retried = wait_for_task(client, replacement["id"])
    assert retried["status"] == "failed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Task.id)).where(Task.retry_of_id == failed["id"])) == 1
        assert db.scalar(select(AuditLog).where(AuditLog.task_id == failed["id"], AuditLog.action == "task.retry")) is not None
    assert client.post(f"/v1/tasks/{replacement['id']}/retry", json=payload).status_code == 202

    completed = create_goal(client, "SO-1001")
    assert client.post(f"/v1/tasks/{completed['id']}/retry", json=payload).status_code == 409


def test_compensation_failure_requires_handoff_before_retry(client):
    with SessionLocal() as db:
        task = Task(goal="查询订单 SO-1001 并预约退货", status="failed", error="报告失败；补偿失败：服务不可用")
        db.add(task)
        db.commit()
        task_id = task.id
    response = client.post(f"/v1/tasks/{task_id}/retry", json={"idempotency_key": "unsafe-retry-0001"})
    assert response.status_code == 409
    assert "转人工" in response.json()["detail"]
    assert client.post(f"/v1/tasks/{task_id}/handoff", json={"reason": "核查预约与补偿状态"}).status_code == 200


def test_handoff_propagates_to_running_tool(client, monkeypatch):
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
    created = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    task_id = created.json()["id"]
    try:
        assert tool_started.wait(2)
        response = client.post(f"/v1/tasks/{task_id}/handoff", json={"reason": "运行中任务转人工核查"})
        assert response.status_code == 200
        assert response.json()["status"] == "handed_off"
    finally:
        release_tool.set()

    task = wait_for_task(client, task_id)
    deadline = time.monotonic() + 2
    while task["steps"][0]["status"] != "cancelled" and time.monotonic() < deadline:
        time.sleep(0.01)
        task = client.get(f"/v1/tasks/{task_id}").json()
    assert task["status"] == "handed_off"
    assert task["steps"][0]["status"] == "cancelled"
    assert all(step["status"] in {"pending", "skipped", "cancelled"} for step in task["steps"][2:])
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
