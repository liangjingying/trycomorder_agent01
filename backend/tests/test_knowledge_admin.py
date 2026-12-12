from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import KnowledgeDocument


def document_payload(**overrides) -> dict:
    payload = {
        "document_key": "quality-exception",
        "title": "质量问题处理说明",
        "kind": "product_manual",
        "version": "1.0",
        "content": "质量问题需要先联系人工客服，不得直接创建退货预约。",
        "acl": ["customer_service", "office", "viewer"],
        "effective_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        "is_active": True,
    }
    payload.update(overrides)
    return payload


def token_headers(client, username: str, password: str) -> dict:
    response = client.post("/v1/auth/token", data={"username": username, "password": password})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def create_document(client, **overrides) -> list[dict]:
    response = client.post("/v1/knowledge/documents", json=document_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


def find_document(documents: list[dict], version: str, key: str = "quality-exception") -> dict:
    return next(document for document in documents if document["document_key"] == key and document["version"] == version)


def test_office_can_create_search_and_audit_document(client):
    documents = create_document(client)
    document = find_document(documents, "1.0")
    assert document["status"] == "current"
    assert document["chunk_count"] == 1
    assert document["source_uri"] == "manual://knowledge/quality-exception/1.0"
    assert document["source_hash"]

    response = client.post(
        "/v1/knowledge/search",
        json={"query": "质量问题如何处理", "kind": "product_manual", "limit": 3},
    )
    assert response.status_code == 200
    assert response.json()[0]["document_key"] == "quality-exception"
    assert "人工客服" in response.json()[0]["citation_span"]

    audit_response = client.get("/v1/audit")
    assert audit_response.status_code == 200
    record = next(record for record in audit_response.json() if record["action"] == "knowledge.create")
    assert record["resource_id"] == document["id"]
    assert record["details"]["version"] == "1.0"
    assert "content" not in record["details"]


def test_viewer_only_sees_allowed_documents_and_cannot_manage(client):
    documents = create_document(client, acl=["office"])
    document = find_document(documents, "1.0")
    viewer = token_headers(client, "viewer", "Viewer123!")

    response = client.get("/v1/knowledge/documents", headers=viewer)
    assert response.status_code == 200
    assert all(item["document_key"] != "quality-exception" for item in response.json())
    assert client.post("/v1/knowledge/documents", headers=viewer, json=document_payload(version="2.0")).status_code == 403
    assert client.post(
        f"/v1/knowledge/documents/{document['id']}/activation",
        headers=viewer,
        json={"is_active": False},
    ).status_code == 403
    search = client.post(
        "/v1/knowledge/search",
        headers=viewer,
        json={"query": "质量问题", "kind": "product_manual"},
    )
    assert search.status_code == 200
    assert all(item["document_key"] != "quality-exception" for item in search.json())


def test_duplicate_version_and_invalid_schedule_are_rejected(client):
    create_document(client)
    duplicate = client.post("/v1/knowledge/documents", json=document_payload())
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "同一文档标识下已存在该版本。"

    invalid_acl = client.post("/v1/knowledge/documents", json=document_payload(version="2.0", acl=["administrator"]))
    assert invalid_acl.status_code == 422
    invalid_schedule = client.post(
        "/v1/knowledge/documents",
        json=document_payload(
            version="2.0",
            effective_at="2026-11-20T10:00:00+00:00",
            expires_at="2026-11-20T09:00:00+00:00",
        ),
    )
    assert invalid_schedule.status_code == 422
    naive_schedule = client.post(
        "/v1/knowledge/documents",
        json=document_payload(version="2.0", effective_at="2026-11-20T10:00:00"),
    )
    assert naive_schedule.status_code == 422


def test_activating_historical_version_rolls_back_current_version(client):
    documents = create_document(client)
    original = find_document(documents, "1.0")
    documents = create_document(
        client,
        version="2.0",
        content="质量问题统一由办公角色复核，不再由人工客服处理。",
    )
    assert find_document(documents, "1.0")["is_active"] is False
    assert find_document(documents, "2.0")["status"] == "current"

    response = client.post(f"/v1/knowledge/documents/{original['id']}/activation", json={"is_active": True})
    assert response.status_code == 200
    documents = response.json()
    assert find_document(documents, "1.0")["status"] == "current"
    assert find_document(documents, "2.0")["is_active"] is False

    search = client.post("/v1/knowledge/search", json={"query": "质量问题", "kind": "product_manual"})
    created_result = next(item for item in search.json() if item["document_key"] == "quality-exception")
    assert created_result["version"] == "1.0"
    assert "人工客服" in created_result["content"]

    response = client.post(f"/v1/knowledge/documents/{original['id']}/activation", json={"is_active": False})
    assert response.status_code == 200
    assert find_document(response.json(), "1.0")["status"] == "disabled"
    search = client.post("/v1/knowledge/search", json={"query": "质量问题", "kind": "product_manual"})
    assert all(item["document_key"] != "quality-exception" for item in search.json())


def test_scheduled_version_automatically_supersedes_previous_when_effective(client):
    now = datetime.now(timezone.utc)
    documents = create_document(client)
    original = find_document(documents, "1.0")
    documents = create_document(
        client,
        version="2.0",
        content="质量问题生效后由办公角色统一处理。",
        effective_at=(now + timedelta(days=1)).isoformat(),
    )
    assert find_document(documents, "1.0")["status"] == "current"
    assert find_document(documents, "2.0")["status"] == "scheduled"

    with SessionLocal() as db:
        future = db.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.tenant_id == "tenant-a",
                KnowledgeDocument.document_key == "quality-exception",
                KnowledgeDocument.version == "2.0",
            )
        )
        future.effective_at = datetime.now(timezone.utc)
        db.commit()

    search = client.post("/v1/knowledge/search", json={"query": "质量问题", "kind": "product_manual"})
    created_results = [item for item in search.json() if item["document_key"] == "quality-exception"]
    assert len(created_results) == 1
    assert created_results[0]["version"] == "2.0"
    documents = client.get("/v1/knowledge/documents").json()
    assert find_document(documents, "1.0")["status"] == "superseded"
    assert find_document(documents, "2.0")["status"] == "current"
    assert original["status"] == "current"


def test_cross_tenant_documents_cannot_be_listed_or_changed(client):
    documents = create_document(client)
    document = find_document(documents, "1.0")
    tenant_b = token_headers(client, "tenantb", "TenantB123!")

    response = client.get("/v1/knowledge/documents", headers=tenant_b)
    assert response.status_code == 200
    assert all(item["document_key"] != "quality-exception" for item in response.json())
    activation = client.post(
        f"/v1/knowledge/documents/{document['id']}/activation",
        headers=tenant_b,
        json={"is_active": False},
    )
    assert activation.status_code == 404
    search = client.post(
        "/v1/knowledge/search",
        headers=tenant_b,
        json={"query": "质量问题", "kind": "product_manual"},
    )
    assert search.status_code == 200
    assert search.json() == []
