from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog
from tests.conftest import wait_for_task


def login(client, username="operator", password="Demo123!") -> str:
    response = client.post("/v1/auth/token", data={"username": username, "password": password})
    assert response.status_code == 200
    token = response.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return token


def create_goal(client, goal: str) -> dict:
    response = client.post("/v1/tasks", json={"goal": goal})
    assert response.status_code == 202
    created = response.json()
    return wait_for_task(client, created["id"])


def test_auth_required_and_invalid_credentials_are_rejected(client):
    client.headers.pop("Authorization", None)
    assert client.get("/v1/tasks").status_code == 401
    assert client.get("/v1/orders").status_code == 401
    assert client.get("/v1/auth/me").status_code == 401
    response = client.post("/v1/auth/token", data={"username": "operator", "password": "wrong"})
    assert response.status_code == 401
    client.headers["Authorization"] = "Bearer invalid-token"
    assert client.get("/v1/tasks").status_code == 401


def test_login_returns_identity_and_current_user(client):
    token = login(client)
    assert token
    response = client.get("/v1/auth/me")
    assert response.status_code == 200
    assert response.json()["username"] == "operator"
    assert response.json()["tenant_id"] == "tenant-a"
    assert "office" in response.json()["roles"]


def test_viewer_can_query_but_cannot_create_or_confirm_after_sales(client):
    login(client, "viewer", "Viewer123!")
    response = client.post(
        "/v1/tasks",
        json={"goal": "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert response.status_code == 403
    task = create_goal(client, "SO-1001")
    assert task["status"] == "completed"
    assert task["risk_level"] == "read_only"

    login(client)
    waiting = create_goal(client, "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
    assert waiting["status"] == "waiting_confirmation"
    login(client, "viewer", "Viewer123!")
    response = client.post(
        f"/v1/tasks/{waiting['id']}/confirm",
        json={"confirmed": True, "idempotency_key": "viewer-denied-0001"},
    )
    assert response.status_code == 403
    assert client.get(f"/v1/tasks/{waiting['id']}").json()["status"] == "waiting_confirmation"


def test_cross_tenant_tasks_orders_artifacts_and_events_are_not_accessible(client):
    task = create_goal(client, "SO-1001")
    artifact_task = create_goal(client, "查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报")
    artifact_id = artifact_task["artifacts"][0]["id"]

    login(client, "tenantb", "TenantB123!")
    assert client.get(f"/v1/tasks/{task['id']}").status_code == 404
    assert client.get(f"/v1/tasks/{task['id']}/events").status_code == 404
    assert client.get(f"/v1/artifacts/{artifact_id}/download").status_code == 404
    orders = client.get("/v1/orders").json()
    assert [order["id"] for order in orders] == ["SO-2001"]
    assert all(item["id"] != task["id"] for item in client.get("/v1/tasks").json())


def test_tenant_b_faq_uses_only_its_own_knowledge(client):
    login(client, "tenantb", "TenantB123!")
    task = create_goal(client, "退货政策如何规定？")
    assert task["status"] == "completed"
    assert "九十天" in task["result"]["answer"]
    assert task["result"]["citations"][0]["source_uri"].startswith("demo://knowledge/after-sales-7d/")
    assert "七天内" not in task["result"]["answer"]


def test_sse_requires_auth_and_supports_authenticated_replay(client):
    task = create_goal(client, "SO-1001")
    client.headers.pop("Authorization", None)
    assert client.get(f"/v1/tasks/{task['id']}/events").status_code == 401
    login(client)
    response = client.get(f"/v1/tasks/{task['id']}/events", params={"after": 0})
    assert response.status_code == 200
    assert "event: COMPLETED" in response.text
    assert "id: 1" in response.text


def test_audit_records_login_tasks_and_tools_with_role_protection(client):
    task = create_goal(client, "SO-1001")
    response = client.get("/v1/audit")
    assert response.status_code == 200
    records = response.json()
    actions = {record["action"] for record in records}
    assert "auth.login" in actions
    assert "task.create" in actions
    assert "tool.get_order" in actions
    assert any(record["task_id"] == task["id"] for record in records)
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "tool.get_order")).tenant_id == "tenant-a"

    login(client, "viewer", "Viewer123!")
    assert client.get("/v1/audit").status_code == 403
