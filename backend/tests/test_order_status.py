from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Artifact, ReturnAppointment
from tests.conftest import wait_for_task


def create_goal(client, goal: str) -> dict:
    response = client.post("/v1/tasks", json={"goal": goal})
    assert response.status_code == 202
    created = response.json()
    return wait_for_task(client, created["id"])


def test_plain_order_id_completes_read_only_query(client):
    task = create_goal(client, "SO-1001")
    assert task["status"] == "completed"
    assert task["risk_level"] == "read_only"
    assert task["result"]["kind"] == "order_status"
    assert task["result"]["order_id"] == "SO-1001"
    assert task["context"]["order"]["product"] == "便携式显示器"
    assert len(task["steps"]) == 1
    assert task["steps"][0]["status"] == "completed"
    assert task["artifacts"] == []
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_order_id_adjacent_to_chinese_is_recognized(client):
    task = create_goal(client, "查询订单SO-1002的进度，符合条件则预约退货，并生成售后周报")
    assert task["status"] == "completed"
    assert task["result"]["order_id"] == "SO-1002"
    assert task["result"]["eligible"] is False
    assert len(task["steps"]) == 5


def test_missing_order_in_direct_query_fails_cleanly(client):
    task = create_goal(client, "查询订单SO-9999的进度")
    assert task["status"] == "failed"
    assert "SO-9999 不存在" in task["error"]
    assert task["steps"][0]["status"] == "failed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Artifact.id))) == 0
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0
