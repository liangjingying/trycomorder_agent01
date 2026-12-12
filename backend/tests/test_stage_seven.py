from tests.test_auth import create_goal, login
from tests.test_stage_five import parse_sse


def test_trace_links_events_tools_audit_and_ag_ui(client):
    task = create_goal(client, "SO-1001")
    assert len(task["trace_id"]) == 36
    response = client.get(f"/v1/tasks/{task['id']}/trace")
    assert response.status_code == 200
    trace = response.json()
    assert trace["task_id"] == task["id"]
    assert trace["trace_id"] == task["trace_id"]
    assert trace["status"] == "completed"
    assert trace["failed_components"] == []
    tool = next(span for span in trace["spans"] if span["kind"] == "tool")
    assert tool["name"] == "get_order"
    assert tool["status"] == "ok"
    assert tool["duration_ms"] >= 0
    assert [event["name"] for event in trace["spans"] if event["kind"] == "event"] == [
        "RUN_STARTED",
        "PLAN_UPDATED",
        "TOOL_CALLED",
        "TOOL_FINISHED",
        "VERIFIED",
        "COMPLETED",
    ]
    assert {record["action"] for record in trace["audit"]} == {"task.create", "tool.get_order"}

    stream = client.get(f"/v1/tasks/{task['id']}/events", params={"format": "ag_ui"})
    assert stream.headers["x-trace-id"] == task["trace_id"]
    events = parse_sse(stream)
    assert all(event[2]["trace_id"] == task["trace_id"] for event in events)


def test_failed_trace_identifies_tool_and_orchestrator_event(client):
    task = create_goal(client, "查询订单 SO-9999 并预约退货")
    assert task["summary"]["failed_components"] == ["tool:get_order"]
    trace = client.get(f"/v1/tasks/{task['id']}/trace").json()
    assert trace["failed_components"] == ["tool:get_order"]
    tool = next(span for span in trace["spans"] if span["kind"] == "tool" and span["name"] == "get_order")
    assert tool["status"] == "error"
    assert "不存在" in tool["details"]["error"]
    failed_event = next(span for span in trace["spans"] if span["name"] == "FAILED")
    assert failed_event["component"] == "orchestrator"
    assert failed_event["status"] == "error"


def test_retry_uses_a_new_correlated_task_trace(client):
    failed = create_goal(client, "查询订单 SO-9999 并预约退货")
    response = client.post(f"/v1/tasks/{failed['id']}/retry", json={"idempotency_key": "trace-retry-0001"})
    assert response.status_code == 202
    replacement = response.json()
    assert replacement["trace_id"] != failed["trace_id"]
    trace = client.get(f"/v1/tasks/{replacement['id']}/trace").json()
    assert trace["trace_id"] == replacement["trace_id"]
    assert trace["task_id"] == replacement["id"]


def test_trace_requires_authentication_and_tenant_membership(client):
    task = create_goal(client, "SO-1001")
    client.headers.pop("Authorization", None)
    assert client.get(f"/v1/tasks/{task['id']}/trace").status_code == 401
    login(client, "tenantb", "TenantB123!")
    assert client.get(f"/v1/tasks/{task['id']}/trace").status_code == 404


def test_trace_overview_aggregates_status_latency_and_failures(client):
    completed = create_goal(client, "SO-1001")
    failed = create_goal(client, "查询订单 SO-9999 并预约退货")
    waiting = create_goal(client, "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
    handed_off = client.post(f"/v1/tasks/{waiting['id']}/handoff", json={"reason": "人工核查观测链路"}).json()

    response = client.get("/v1/trace/overview")
    assert response.status_code == 200
    overview = response.json()
    assert overview["total_tasks"] == 3
    assert overview["window_size"] == 3
    assert overview["by_status"]["completed"] == 1
    assert overview["by_status"]["failed"] == 1
    assert overview["by_status"]["handed_off"] == 1
    assert overview["completion_rate"] == 0.3333
    assert overview["tool_calls"] == 6
    assert overview["tool_failures"] == 1
    assert overview["avg_duration_ms"] >= 0
    assert overview["p50_duration_ms"] >= 0
    assert overview["p95_duration_ms"] >= overview["p50_duration_ms"]
    assert overview["failed_components"] == [{"component": "tool:get_order", "count": 1}]
    assert overview["recent_failures"][0]["task_id"] == failed["id"]
    assert overview["recent_failures"][0]["trace_id"] == failed["trace_id"]
    assert overview["recent_failures"][0]["failed_components"] == ["tool:get_order"]
    assert completed["trace_id"] != handed_off["trace_id"]


def test_trace_overview_empty_window_and_percentile_rule(client):
    overview = client.get("/v1/trace/overview").json()
    assert overview["total_tasks"] == 0
    assert overview["completion_rate"] == 0
    assert overview["p50_duration_ms"] is None
    assert overview["recent_failures"] == []
    from app.services.trace import percentile_nearest_rank

    assert percentile_nearest_rank([400, 100, 300, 200], 0.5) == 200
    assert percentile_nearest_rank([400, 100, 300, 200], 0.95) == 400


def test_trace_overview_requires_auth_and_filters_tenant(client):
    create_goal(client, "SO-1001")
    client.headers.pop("Authorization", None)
    assert client.get("/v1/trace/overview").status_code == 401

    login(client, "tenantb", "TenantB123!")
    tenant_task = create_goal(client, "SO-2001")
    overview = client.get("/v1/trace/overview").json()
    assert overview["total_tasks"] == 1
    assert overview["by_status"]["completed"] == 1
    assert overview["failed_components"] == []
    trace = client.get(f"/v1/tasks/{tenant_task['id']}/trace").json()
    assert trace["trace_id"] == tenant_task["trace_id"]
    assert client.get("/v1/trace/overview", params={"limit": 0}).status_code == 422
