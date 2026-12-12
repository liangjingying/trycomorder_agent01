from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import SkillVersion, Task, ToolCall
from app.services.skills import AFTER_SALES_SKILL_KEY
from tests.conftest import wait_for_task
from tests.test_auth import create_goal


GOAL = "查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"


def get_skill() -> SkillVersion:
    with SessionLocal() as db:
        return db.scalar(select(SkillVersion).where(SkillVersion.skill_key == AFTER_SALES_SKILL_KEY))


def test_skill_registry_exposes_version_permissions_and_actual_plan(client):
    response = client.get("/v1/skills")
    assert response.status_code == 200
    skill = next(item for item in response.json() if item["skill_key"] == "after_sales")
    assert skill["version"] == "1.0.0"
    assert skill["is_active"] is True
    assert skill["required_roles"] == ["customer_service", "office"]
    assert len(skill["checksum"]) == 64
    assert skill["plan"]["route"] == "after_sales"
    assert [step["tool"] for step in skill["plan"]["steps"]] == [
        "get_order",
        "search_after_sales_policy",
        "check_return_eligibility",
        "create_return_appointment",
        "generate_after_sales_report",
    ]
    assert "cancel_return_appointment" in skill["tools"]
    assert skill["references"]


def test_after_sales_execution_records_registered_skill_version(client):
    task = create_goal(client, GOAL)
    assert task["status"] == "waiting_confirmation"
    skill = get_skill()
    assert task["context"]["skill"] == {
        "key": "after_sales",
        "version": "1.0.0",
        "checksum": skill.checksum,
    }
    assert task["context"]["plan"] == skill.manifest["plan"]


def test_disabled_skill_blocks_create_and_retry_but_not_read_only_routes(client):
    failed = create_goal(client, "查询订单 SO-9999 并预约退货")
    with SessionLocal() as db:
        skill = db.scalar(select(SkillVersion).where(SkillVersion.skill_key == AFTER_SALES_SKILL_KEY))
        skill.is_active = False
        db.commit()

    created = client.post("/v1/tasks", json={"goal": GOAL})
    assert created.status_code == 409
    assert "未启用" in created.json()["detail"]
    retry = client.post(f"/v1/tasks/{failed['id']}/retry", json={"idempotency_key": "disabled-skill-retry-1"})
    assert retry.status_code == 409
    read_only = create_goal(client, "SO-1001")
    assert read_only["status"] == "completed"
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Task.id)).where(Task.retry_of_id == failed["id"])) == 0


def test_skill_disabled_after_queueing_stops_before_tools(client):
    with SessionLocal() as db:
        task = Task(goal=GOAL)
        db.add(task)
        db.flush()
        skill = db.scalar(select(SkillVersion).where(SkillVersion.skill_key == AFTER_SALES_SKILL_KEY))
        skill.is_active = False
        db.commit()
        task_id = task.id

    task = wait_for_task(client, task_id)
    assert task["status"] == "failed"
    assert "不可用或未启用" in task["error"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count(ToolCall.id)).where(ToolCall.task_id == task_id)) == 0


def test_manifest_tampering_fails_checksum_before_execution(client):
    with SessionLocal() as db:
        skill = db.scalar(select(SkillVersion).where(SkillVersion.skill_key == AFTER_SALES_SKILL_KEY))
        manifest = dict(skill.manifest)
        manifest["tools"] = [*manifest["tools"], "delete_order"]
        skill.manifest = manifest
        db.commit()

    response = client.post("/v1/tasks", json={"goal": GOAL})
    assert response.status_code == 409
    assert "校验和" in response.json()["detail"]
