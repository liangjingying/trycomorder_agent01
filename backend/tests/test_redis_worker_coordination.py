import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import RedisError

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import Task
from app.services.runner import run_task
from app.services.worker import PersistentWorker, WorkerLeaseLostError
from app.services.worker_coordination import (
    RedisWorkerCoordinator,
    WorkerCoordinationUnavailable,
    get_worker_coordinator,
    prepare_worker_coordination,
)


GOAL = "查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报"


@pytest.fixture
def redis_coordination(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(settings, "worker_coordination_provider", "redis")
    monkeypatch.setattr(settings, "worker_mode", "external")
    monkeypatch.setattr(
        Redis,
        "from_url",
        lambda *args, **kwargs: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    get_worker_coordinator.cache_clear()
    yield server
    get_worker_coordinator.cache_clear()


def create_queued_task() -> str:
    with SessionLocal() as db:
        task = Task(goal=GOAL)
        db.add(task)
        db.commit()
        return task.id


def login(client: TestClient) -> None:
    response = client.post("/v1/auth/token", data={"username": "operator", "password": "Demo123!"})
    assert response.status_code == 200
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


def test_redis_lock_is_atomic_and_only_owner_can_renew_or_release():
    server = fakeredis.FakeServer()
    coordinators = [
        RedisWorkerCoordinator(fakeredis.FakeRedis(server=server, decode_responses=True))
        for _ in range(4)
    ]
    owners = ["owner-a", "owner-b", "owner-c", "owner-d"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        claims = list(
            executor.map(
                lambda item: item[0].acquire("shared-task", item[1], 15),
                zip(coordinators, owners),
            )
        )

    assert sum(claims) == 1
    owner_index = claims.index(True)
    owner = owners[owner_index]
    for index, store in enumerate(coordinators):
        assert store.renew("shared-task", owners[index], 15) is (index == owner_index)
    coordinators[(owner_index + 1) % 4].release("shared-task", "not-the-owner")
    assert coordinators[owner_index].assert_owner("shared-task", owner) is None
    coordinators[owner_index].release("shared-task", owner)
    with pytest.raises(WorkerLeaseLostError, match="租约"):
        coordinators[owner_index].assert_owner("shared-task", owner)


def test_redis_recovery_preserves_database_ownership_and_completes(redis_coordination):
    task_id = create_queued_task()
    crashed = PersistentWorker(run_task, "redis-worker-crashed")
    recovered = PersistentWorker(run_task, "redis-worker-recovered")
    coordinator = get_worker_coordinator()

    assert crashed.claim_task(task_id) is True
    assert recovered.claim_task(task_id) is False
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        task.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    coordinator.client.delete(coordinator._key("lease", task_id))

    asyncio.run(recovered.execute(task_id))

    assert crashed.renew_lease(task_id) is False
    crashed.release_task(task_id)
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "completed"
        assert task.worker_attempts == 2
        assert task.worker_id is None
        assert task.lease_expires_at is None


@pytest.mark.parametrize("action", ["cancel", "reject", "handoff"])
def test_cancellation_signals_are_shared_across_instances(redis_coordination, action):
    with TestClient(app) as client:
        login(client)
        created = client.post("/v1/tasks", json={"goal": GOAL})
        assert created.status_code == 202
        task_id = created.json()["id"]
        if action == "reject":
            with SessionLocal() as db:
                task = db.get(Task, task_id)
                task.status = "waiting_confirmation"
                db.commit()
            response = client.post(
                f"/v1/tasks/{task_id}/confirm",
                json={"confirmed": False, "idempotency_key": "redis-reject-0001"},
            )
        elif action == "handoff":
            response = client.post(f"/v1/tasks/{task_id}/handoff", json={"reason": "跨实例人工接管"})
        else:
            response = client.post(f"/v1/tasks/{task_id}/cancel")
        assert response.status_code == 200
        assert client.get("/health").json()["worker"]["coordination"] == "redis"

    other_instance = RedisWorkerCoordinator(
        fakeredis.FakeRedis(server=redis_coordination, decode_responses=True)
    )
    assert other_instance.cancellation_requested(task_id) is True
    assert other_instance.client.ttl(other_instance._key("cancel", task_id)) > 0


def test_cancellation_signal_stops_lease_renewal(redis_coordination):
    task_id = create_queued_task()
    worker = PersistentWorker(run_task, "redis-cancelled-worker")
    coordinator = get_worker_coordinator()
    assert worker.claim_task(task_id) is True

    coordinator.request_cancellation(task_id)

    assert worker.renew_lease(task_id) is False
    worker.release_task(task_id)


def test_redis_startup_and_claim_fail_closed(redis_coordination, monkeypatch):
    task_id = create_queued_task()
    coordinator = get_worker_coordinator()

    def fail(*args, **kwargs):
        raise RedisError("connection lost")

    monkeypatch.setattr(coordinator.client, "ping", fail)
    with pytest.raises(WorkerCoordinationUnavailable, match="Redis"):
        prepare_worker_coordination()

    monkeypatch.setattr(coordinator.client, "set", fail)
    with pytest.raises(WorkerCoordinationUnavailable, match="Redis"):
        PersistentWorker(run_task, "redis-unavailable").claim_task(task_id)
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "queued"
        assert task.worker_attempts == 0


def test_terminal_heartbeat_release_does_not_create_false_lease_error(redis_coordination, monkeypatch):
    task_id = create_queued_task()
    monkeypatch.setattr(settings, "worker_lease_seconds", 0.06)

    def complete_then_wait(*_):
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            task.status = "completed"
            db.commit()
        time.sleep(0.08)

    worker = PersistentWorker(complete_then_wait, "redis-terminal-release")
    asyncio.run(worker.execute(task_id))

    with SessionLocal() as db:
        assert db.get(Task, task_id).status == "completed"


def test_runtime_redis_failure_does_not_report_success(redis_coordination, monkeypatch):
    task_id = create_queued_task()
    coordinator = get_worker_coordinator()

    def run_briefly(*_):
        time.sleep(0.05)

    worker = PersistentWorker(run_briefly, "redis-runtime-failure")

    def fail(*args, **kwargs):
        raise RedisError("connection lost")

    monkeypatch.setattr(coordinator.client, "exists", fail)
    with pytest.raises(WorkerCoordinationUnavailable, match="Redis"):
        asyncio.run(worker.execute(task_id))

    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "failed"
        assert "Redis Worker 协调服务不可用" in task.error
        assert task.worker_id is None
