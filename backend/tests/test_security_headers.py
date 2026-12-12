from app.config import settings


def test_api_security_headers_cover_public_and_error_responses(client):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    assert health.headers["X-Content-Type-Options"] == "nosniff"
    assert health.headers["X-Frame-Options"] == "DENY"
    assert health.headers["X-XSS-Protection"] == "0"
    assert health.headers["Referrer-Policy"] == "no-referrer"
    assert "camera=()" in health.headers["Permissions-Policy"]
    assert health.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert health.headers["Cross-Origin-Resource-Policy"] == "cross-origin"
    assert "Strict-Transport-Security" not in health.headers

    client.cookies.clear()
    unauthorized = client.post("/v1/auth/refresh")
    assert unauthorized.status_code == 401
    assert unauthorized.headers["Cache-Control"] == "no-store"
    assert unauthorized.headers["Content-Security-Policy"] == health.headers["Content-Security-Policy"]


def test_hsts_is_only_emitted_when_explicitly_enabled(client, monkeypatch):
    monkeypatch.setattr(settings, "security_hsts_enabled", True)
    response = client.get("/health")
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
