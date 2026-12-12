from sqlalchemy import select

from app.db import SessionLocal
from app.models import KnowledgeDocument
from tests.conftest import wait_for_task


def create_goal(client, goal: str) -> dict:
    response = client.post("/v1/tasks", json={"goal": goal})
    assert response.status_code == 202
    created = response.json()
    return wait_for_task(client, created["id"])


def test_faq_returns_current_policy_with_verifiable_citation(client):
    task = create_goal(client, "七天无理由退货政策是什么？")
    assert task["status"] == "completed"
    assert task["result"]["kind"] == "faq"
    assert "七天内" in task["result"]["answer"]
    citation = task["result"]["citations"][0]
    assert citation["version"] == "2026.1"
    assert citation["citation_span"] in citation["content"]
    assert citation["source_uri"].startswith("demo://knowledge/")
    assert task["context"]["policy"]["version"] == "2026.1"
    assert task["artifacts"] == []


def test_faq_without_evidence_withholds_factual_answer(client):
    task = create_goal(client, "如何计算量子跃迁燃料配额？")
    assert task["status"] == "completed"
    assert task["result"]["kind"] == "faq"
    assert task["result"]["citations"] == []
    assert "未找到" in task["result"]["answer"]
    assert "policy" not in task["context"]


def test_after_sales_uses_retrieved_policy_provenance(client):
    task = create_goal(client, "查询订单 SO-1002 进度，符合条件则预约退货，并生成售后周报")
    assert task["status"] == "completed"
    assert task["context"]["policy"]["source_uri"] == "demo://knowledge/after-sales-7d/2026.1"
    assert task["context"]["eligibility"]["policy_version"] == "2026.1"
    assert "demo://knowledge/after-sales-7d/2026.1" in task["artifacts"][0]["content"]


def test_after_sales_stops_when_no_current_policy_is_available(client):
    with SessionLocal() as db:
        documents = db.scalars(
            select(KnowledgeDocument).where(KnowledgeDocument.kind == "after_sales_policy")
        ).all()
        for document in documents:
            document.is_active = False
        db.commit()

    task = create_goal(client, "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报")
    assert task["status"] == "failed"
    assert "未找到当前有效" in task["error"]
    assert task["steps"][0]["status"] == "completed"
    assert task["steps"][1]["status"] == "failed"
    assert task["steps"][2]["status"] == "pending"
    assert task["artifacts"] == []
