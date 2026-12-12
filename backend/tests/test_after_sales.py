from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Artifact, Event, ReturnAppointment
from tests.conftest import wait_for_task


def create_task(client, order_id: str) -> dict:
    response = client.post(
        "/v1/tasks",
        json={"goal": f"查询订单 {order_id} 进度，符合条件则预约退货，并生成售后周报"},
    )
    assert response.status_code == 202
    return wait_for_task(client, response.json()["id"])


def test_eligible_order_requires_confirmation_and_is_idempotent(client):
    created = create_task(client, "SO-1001")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "waiting_confirmation"
    assert task["confirmation_preview"]["order_id"] == "SO-1001"
    assert task["steps"][3]["status"] == "pending"

    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0

    confirmation = {"confirmed": True, "idempotency_key": "confirm-test-0001"}
    response = client.post(f"/v1/tasks/{created['id']}/confirm", json=confirmation)
    assert response.status_code == 200
    task = wait_for_task(client, created["id"])
    assert task["status"] == "completed"
    assert task["result"]["eligible"] is True
    assert task["result"]["appointment_id"]
    assert len(task["artifacts"]) == 1
    assert "售后处理周报" in task["artifacts"][0]["content"]

    repeated = client.post(f"/v1/tasks/{created['id']}/confirm", json=confirmation)
    assert repeated.status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
        assert db.scalar(select(func.count(Artifact.id))) == 1


def test_concurrent_confirmation_is_applied_once_without_reopening_completion(client):
    created = create_task(client, "SO-1001")
    confirmation = {"confirmed": True, "idempotency_key": "confirm-concurrent-0001"}

    def confirm_once(_: int) -> int:
        return client.post(f"/v1/tasks/{created['id']}/confirm", json=confirmation).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(confirm_once, range(8)))
    assert statuses == [200] * 8
    task = wait_for_task(client, created["id"])
    assert task["status"] == "completed"
    assert client.get(f"/v1/tasks/{created['id']}").json()["status"] == "completed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 1
        assert db.scalar(select(func.count(Artifact.id))) == 1
        assert db.scalar(
            select(func.count(Event.id)).where(Event.task_id == created["id"], Event.type == "CONFIRMED")
        ) == 1


def test_expired_order_never_creates_appointment(client):
    created = create_task(client, "SO-1002")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "completed"
    assert task["result"]["eligible"] is False
    assert task["result"]["appointment_id"] is None
    assert task["steps"][3]["status"] == "skipped"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_missing_order_fails_without_side_effects(client):
    created = create_task(client, "SO-9999")
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "failed"
    assert "不存在" in task["error"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_user_can_reject_confirmation(client):
    created = create_task(client, "SO-1001")
    response = client.post(
        f"/v1/tasks/{created['id']}/confirm",
        json={"confirmed": False, "idempotency_key": "reject-test-0001"},
    )
    assert response.status_code == 200
    task = client.get(f"/v1/tasks/{created['id']}").json()
    assert task["status"] == "cancelled"
    assert task["steps"][3]["status"] == "skipped"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ReturnAppointment.id))) == 0


def test_events_have_monotonic_sequence(client):
    created = create_task(client, "SO-1002")
    with SessionLocal() as db:
        from app.models import Event

        sequences = list(db.scalars(select(Event.seq).where(Event.task_id == created["id"]).order_by(Event.seq)))
    assert sequences == list(range(1, len(sequences) + 1))
    assert len(sequences) >= 8
