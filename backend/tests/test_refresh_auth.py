from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import fakeredis
import jwt
from sqlalchemy import func, select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditLog, RefreshSession, RevokedToken, utcnow
from app.services.auth_state import RedisAuthStateStore


def set_refresh_cookie(client, token: str) -> None:
    client.cookies.clear()
    client.cookies.set(settings.auth_cookie_name, token)


def test_login_sets_http_only_cookie_and_stores_only_token_hash(client):
    response = client.post("/v1/auth/token", data={"username": "operator", "password": "Demo123!"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert "Path=/v1/auth" in cookie
    assert "Max-Age=" in cookie

    access = jwt.decode(response.json()["access_token"], settings.jwt_secret, algorithms=["HS256"])
    assert access["exp"] - access["iat"] == settings.jwt_expire_minutes * 60
    assert access["sid"]
    refresh_token = client.cookies.get(settings.auth_cookie_name)
    with SessionLocal() as db:
        sessions = db.scalars(select(RefreshSession).where(RefreshSession.family_id == access["sid"])).all()
        assert len(sessions) == 1
        assert sessions[0].token_hash != refresh_token
        assert len(sessions[0].token_hash) == 64


def test_refresh_rotates_cookie_and_replay_revokes_entire_family(client):
    original = client.cookies.get(settings.auth_cookie_name)
    refreshed = client.post("/v1/auth/refresh")
    assert refreshed.status_code == 200
    replacement = client.cookies.get(settings.auth_cookie_name)
    assert replacement != original
    replacement_access = refreshed.json()["access_token"]

    set_refresh_cookie(client, original)
    replayed = client.post("/v1/auth/refresh")
    assert replayed.status_code == 401
    assert "重复使用" in replayed.json()["detail"]

    set_refresh_cookie(client, replacement)
    assert client.post("/v1/auth/refresh").status_code == 401
    client.headers["Authorization"] = f"Bearer {replacement_access}"
    assert client.get("/v1/auth/me").status_code == 401
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "auth.refresh_replay")) is not None
        sessions = db.scalars(select(RefreshSession)).all()
        assert len(sessions) == 2
        assert all(session.revoked_at is not None for session in sessions)


def test_concurrent_refresh_has_one_winner_and_rejects_other(client):
    original = client.cookies.get(settings.auth_cookie_name)
    set_refresh_cookie(client, original)
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: client.post("/v1/auth/refresh"), range(2)))

    assert sorted(response.status_code for response in responses) == [200, 401]
    successful = next(response for response in responses if response.status_code == 200)
    client.headers["Authorization"] = f"Bearer {successful.json()['access_token']}"
    assert client.get("/v1/auth/me").status_code == 401
    with SessionLocal() as db:
        assert db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "auth.refresh_replay")) == 1


def test_logout_revokes_refresh_family_and_clears_cookie(client):
    assert client.post("/v1/auth/logout").status_code == 200
    assert client.post("/v1/auth/refresh").status_code == 401
    with SessionLocal() as db:
        sessions = db.scalars(select(RefreshSession)).all()
        assert sessions
        assert all(session.revoked_at is not None for session in sessions)


def test_expired_refresh_session_cannot_be_rotated(client):
    with SessionLocal() as db:
        session = db.scalar(select(RefreshSession))
        session.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert client.post("/v1/auth/refresh").status_code == 401


def test_login_cleans_expired_database_auth_state(client):
    with SessionLocal() as db:
        db.add(
            RefreshSession(
                token_hash="expired" * 8 + "0" * 8,
                family_id="expired-family",
                user_id="user-operator",
                expires_at=utcnow() - timedelta(seconds=1),
            )
        )
        db.add(RevokedToken(jti="expired-jti", expires_at=utcnow() - timedelta(seconds=1)))
        db.add(RevokedToken(jti="active-jti", expires_at=utcnow() + timedelta(minutes=5)))
        db.commit()

        response = client.post("/v1/auth/token", data={"username": "operator", "password": "Demo123!"})
        assert response.status_code == 200

    with SessionLocal() as db:
        assert db.get(RefreshSession, "expired" * 8 + "0" * 8) is None
        assert db.get(RevokedToken, "expired-jti") is None
        assert db.get(RevokedToken, "active-jti") is not None


def test_redis_refresh_rotation_is_atomic_and_does_not_write_database():
    server = fakeredis.FakeServer()
    stores = [
        RedisAuthStateStore(fakeredis.FakeRedis(server=server, decode_responses=True))
        for _ in range(2)
    ]
    old_hash = "a" * 64
    new_hashes = ["b" * 64, "c" * 64]
    family_id = "redis-refresh-family"
    expires_at = utcnow() + timedelta(days=1)
    with SessionLocal() as db:
        stores[0].create_refresh_session(db, old_hash, family_id, "user-operator", expires_at)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda item: item[0].rotate_refresh_session(db, old_hash, item[1]),
                    zip(stores, new_hashes),
                )
            )
        assert sorted(result["status"] for result in results) == ["replayed", "rotated"]
        assert stores[0].is_refresh_family_revoked(db, family_id) is True
        assert stores[1].is_refresh_family_revoked(db, family_id) is True
        assert db.scalar(select(func.count(RefreshSession.token_hash))) == 0
