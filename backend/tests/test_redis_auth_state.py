import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import fakeredis
import pytest
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import RevokedToken, utcnow
from app.services.auth_state import (
    AuthStateUnavailable,
    RedisAuthStateStore,
    get_auth_state_store,
)


@pytest.fixture
def redis_api(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(settings, "auth_state_provider", "redis")
    monkeypatch.setattr(settings, "worker_mode", "external")
    monkeypatch.setattr(
        Redis,
        "from_url",
        lambda *args, **kwargs: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    get_auth_state_store.cache_clear()
    yield server
    get_auth_state_store.cache_clear()


def login(client: TestClient, password: str = "wrong-password"):
    return client.post("/v1/auth/token", data={"username": "operator", "password": password})


def test_login_lockout_is_shared_across_api_instances(redis_api):
    with TestClient(app) as first:
        for _ in range(settings.login_max_failures - 1):
            assert login(first).status_code == 401

    with TestClient(app) as second:
        assert login(second).status_code == 401
        locked = login(second, "Demo123!")
        assert locked.status_code == 429
        assert int(locked.headers["Retry-After"]) > 0
        assert second.get("/health").json()["auth_state"] == "redis"


def test_logout_revocation_is_shared_and_not_written_to_database(redis_api):
    with TestClient(app) as first:
        token = login(first, "Demo123!").json()["access_token"]
        independent_token = login(first, "Demo123!").json()["access_token"]
        first.headers["Authorization"] = f"Bearer {token}"
        assert first.post("/v1/auth/logout").status_code == 200

    with TestClient(app) as second:
        second.headers["Authorization"] = f"Bearer {token}"
        assert second.get("/v1/auth/me").status_code == 401
        second.headers["Authorization"] = f"Bearer {independent_token}"
        assert second.get("/v1/auth/me").status_code == 200

    with SessionLocal() as db:
        assert db.scalars(select(RevokedToken)).all() == []


def test_successful_login_resets_shared_failure_count(redis_api):
    with TestClient(app) as first:
        for _ in range(settings.login_max_failures - 1):
            assert login(first).status_code == 401

    with TestClient(app) as second:
        assert login(second, "Demo123!").status_code == 200
        for _ in range(settings.login_max_failures - 1):
            assert login(second).status_code == 401
        assert login(second, "Demo123!").status_code == 200


def test_login_failures_are_atomic_across_store_instances():
    server = fakeredis.FakeServer()
    stores = [
        RedisAuthStateStore(fakeredis.FakeRedis(server=server, decode_responses=True))
        for _ in range(2)
    ]
    with SessionLocal() as db:
        with ThreadPoolExecutor(max_workers=settings.login_max_failures) as executor:
            calls = [
                executor.submit(stores[index % 2].record_login_failure, db, "operator")
                for index in range(settings.login_max_failures)
            ]
            for call in calls:
                call.result()
        remaining = stores[0].login_lockout_remaining(db, "operator")

    assert remaining is not None
    assert remaining > 0


def test_revocation_and_lockout_expire_automatically():
    client = fakeredis.FakeRedis(decode_responses=True)
    store = RedisAuthStateStore(client)
    with SessionLocal() as db:
        store.revoke_token(db, "short-lived", utcnow() + timedelta(milliseconds=20))
        assert store.is_token_revoked(db, "short-lived")
        time.sleep(0.05)
        assert not store.is_token_revoked(db, "short-lived")

        store.record_login_failure(db, "operator")
        client.hset(store._login_key("operator"), "locked_until", int(time.time()) + 60)
        client.pexpire(store._login_key("operator"), 10)
        assert store.login_lockout_remaining(db, "operator") is not None
        time.sleep(0.02)
        assert store.login_lockout_remaining(db, "operator") is None


def test_redis_failure_returns_503_without_database_fallback(redis_api, monkeypatch):
    with TestClient(app) as client:
        token = login(client, "Demo123!").json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        store = get_auth_state_store()

        def fail(*args, **kwargs):
            raise RedisError("connection lost")

        monkeypatch.setattr(store.client, "exists", fail)
        response = client.get("/v1/auth/me")
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"
        assert "Redis" in response.json()["detail"]


def test_redis_startup_requires_a_successful_ping(redis_api, monkeypatch):
    store = get_auth_state_store()

    def fail():
        raise RedisError("connection refused")

    monkeypatch.setattr(store.client, "ping", fail)
    with pytest.raises(AuthStateUnavailable, match="Redis"):
        with TestClient(app):
            pass
