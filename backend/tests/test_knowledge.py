from datetime import datetime, timedelta, timezone
import json

import httpx
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import KnowledgeDocument
from app.services.embeddings import OpenAICompatibleEmbeddingAdapter
from app.services.knowledge import chunk_text, ingest_document, retrieve_knowledge


class FakeEmbeddings:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "语义" in text or text == "vector" else [0.0, 1.0] for text in texts]


def test_only_current_tenant_policy_with_permission_is_retrieved():
    with SessionLocal() as db:
        results = retrieve_knowledge(db, "七天无理由退货", kind="after_sales_policy")
        assert len(results) == 1
        assert results[0]["version"] == "2026.1"
        assert results[0]["document_key"] == "after-sales-7d"
        assert "十五天" not in results[0]["content"]
        assert "三十天" not in results[0]["content"]
        assert "九十天" not in results[0]["content"]
        assert results[0]["source_hash"]


def test_cross_tenant_and_unauthorized_recall_are_zero():
    with SessionLocal() as db:
        assert retrieve_knowledge(db, "退货", tenant_id="tenant-c") == []
        assert retrieve_knowledge(db, "退货", roles=[]) == []
        assert retrieve_knowledge(db, "退货", roles=["unrelated"]) == []


def test_new_effective_version_replaces_previous_version():
    with SessionLocal() as db:
        ingest_document(
            db,
            document_key="after-sales-7d",
            tenant_id="tenant-a",
            title="七天无理由退货政策",
            kind="after_sales_policy",
            version="2026.2",
            content="商品签收后七天内可申请退货。已激活软件除外。",
            source_uri="demo://knowledge/after-sales-7d/2026.2",
            acl=["customer_service"],
            effective_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        result = retrieve_knowledge(db, "退货政策", kind="after_sales_policy")[0]
        assert result["version"] == "2026.2"
        previous = db.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.document_key == "after-sales-7d",
                KnowledgeDocument.version == "2026.1",
                KnowledgeDocument.tenant_id == "tenant-a",
            )
        )
        assert previous.is_active is False


def test_dense_recall_can_return_semantic_match_without_keyword_match():
    with SessionLocal() as db:
        ingest_document(
            db,
            document_key="semantic-test",
            tenant_id="tenant-a",
            title="语义检索测试",
            kind="test_hybrid",
            version="1.0",
            content="语义搜索用于发现相关证据。",
            source_uri="demo://knowledge/semantic-test/1.0",
            acl=["viewer"],
            effective_at=datetime.now(timezone.utc) - timedelta(days=1),
            embedding_adapter=FakeEmbeddings(),
        )
        results = retrieve_knowledge(db, "vector", kind="test_hybrid", embedding_adapter=FakeEmbeddings())
        assert len(results) == 1
        assert results[0]["document_key"] == "semantic-test"


def test_chunking_preserves_overlap_and_content():
    text = "第一条。" + "售后政策内容" * 80 + "。第二条。" + "办公制度内容" * 80 + "。"
    chunks = chunk_text(text, max_chars=120, overlap=20)
    assert len(chunks) > 1
    assert all(chunks)
    assert chunks[0][-20:] == chunks[1][:20]


def test_openai_compatible_embeddings_orders_results_by_index():
    captured = {}

    def respond(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0, 1]},
                    {"index": 0, "embedding": [1, 0]},
                ]
            },
        )

    configured = settings.model_copy(
        update={
            "embedding_model_name": "embedding-demo",
            "model_api_key": "test-key",
            "model_base_url": "https://model.test/v1",
        }
    )
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        adapter = OpenAICompatibleEmbeddingAdapter(configured, client=client)
        assert adapter.embed(["第一段", "第二段"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert captured["payload"] == {"model": "embedding-demo", "input": ["第一段", "第二段"]}
