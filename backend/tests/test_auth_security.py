"""认证安全专项：登录限流与登出令牌撤销。"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import AuditLog, LoginAttempt, RevokedToken, utcnow


def login(client: TestClient, username: str, password: str):
    return client.post("/v1/auth/token", data={"username": username, "password": password})


def test_repeated_failures_lock_account_with_retry_after(client):
    for _ in range(settings.login_max_failures):
        response = login(client, "operator", "wrong-password")
        assert response.status_code == 401
    locked = login(client, "operator", "wrong-password")
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers
    assert int(locked.headers["Retry-After"]) > 0


def test_lockout_rejects_even_correct_password(client):
    for _ in range(settings.login_max_failures):
        login(client, "operator", "wrong-password")
    response = login(client, "operator", "Demo123!")
    assert response.status_code == 429
    assert "锁定" in response.json()["detail"]


def test_lockout_expires_and_allows_login(client):
    for _ in range(settings.login_max_failures):
        login(client, "operator", "wrong-password")
    assert login(client, "operator", "Demo123!").status_code == 429
    with SessionLocal() as db:
        attempt = db.get(LoginAttempt, "operator")
        attempt.locked_until = utcnow() - timedelta(seconds=1)
        db.commit()
    response = login(client, "operator", "Demo123!")
    assert response.status_code == 200
    with SessionLocal() as db:
        attempt = db.get(LoginAttempt, "operator")
        assert attempt.failed_count == 0
        assert attempt.locked_until is None


def test_successful_login_resets_failure_count(client):
    for _ in range(settings.login_max_failures - 1):
        login(client, "operator", "wrong-password")
    assert login(client, "operator", "Demo123!").status_code == 200
    for _ in range(settings.login_max_failures - 1):
        response = login(client, "operator", "wrong-password")
        assert response.status_code == 401
    with SessionLocal() as db:
        attempt = db.get(LoginAttempt, "operator")
        assert attempt.locked_until is None


def test_logout_revokes_current_token(client):
    assert client.get("/v1/auth/me").status_code == 200
    response = client.post("/v1/auth/logout")
    assert response.status_code == 200
    assert client.get("/v1/auth/me").status_code == 401
    with SessionLocal() as db:
        revoked = db.scalars(select(RevokedToken)).all()
        assert len(revoked) == 1
        logout_audit = db.scalar(select(AuditLog).where(AuditLog.action == "auth.logout"))
        assert logout_audit is not None


def test_other_token_unaffected_by_logout(client):
    first_token = client.headers["Authorization"]
    second_token = login(client, "operator", "Demo123!").json()["access_token"]
    assert client.post("/v1/auth/logout").status_code == 200
    assert client.get("/v1/auth/me").status_code == 401
    client.headers["Authorization"] = f"Bearer {second_token}"
    assert client.get("/v1/auth/me").status_code == 200
    client.headers["Authorization"] = first_token


def test_lockout_is_scoped_per_username(client):
    for _ in range(settings.login_max_failures):
        login(client, "operator", "wrong-password")
    assert login(client, "operator", "Demo123!").status_code == 429
    assert login(client, "viewer", "Viewer123!").status_code == 200
