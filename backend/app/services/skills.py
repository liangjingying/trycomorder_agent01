import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts import PlanSpec
from app.models import SkillVersion
from app.services.planner import default_after_sales_plan, validate_after_sales_plan
from app.services.tools import get_tool_definition


AFTER_SALES_SKILL_KEY = "after_sales"
AFTER_SALES_SKILL_VERSION = "1.0.0"
AFTER_SALES_ENTRYPOINT = "app.services.planner:create_after_sales_plan"


class SkillUnavailableError(Exception):
    pass


class SkillAuthorizationError(Exception):
    pass


def skill_checksum(skill: SkillVersion) -> str:
    payload = {
        "skill_key": skill.skill_key,
        "version": skill.version,
        "description": skill.description,
        "entrypoint": skill.entrypoint,
        "manifest": skill.manifest,
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def build_after_sales_skill() -> SkillVersion:
    plan = validate_after_sales_plan(default_after_sales_plan())
    tools = {step.tool for step in plan.steps}
    tools.update(step.compensation for step in plan.steps if step.compensation)
    for tool in tools:
        get_tool_definition(tool)
    manifest = {
        "required_roles": ["customer_service", "office"],
        "tools": sorted(tools),
        "references": [
            "app/skill_assets/after_sales/SKILL.md",
            "app/skill_assets/after_sales/references/verification.md",
        ],
        "plan": plan.model_dump(mode="json"),
    }
    skill = SkillVersion(
        skill_key=AFTER_SALES_SKILL_KEY,
        version=AFTER_SALES_SKILL_VERSION,
        description="查询订单与当前政策，校验资格，经人工确认后预约退货并生成可验收周报。",
        entrypoint=AFTER_SALES_ENTRYPOINT,
        manifest=manifest,
    )
    skill.checksum = skill_checksum(skill)
    return skill


def seed_skills(db: Session) -> None:
    skill = build_after_sales_skill()
    existing = db.scalar(
        select(SkillVersion).where(
            SkillVersion.skill_key == skill.skill_key,
            SkillVersion.version == skill.version,
        )
    )
    if existing is not None:
        if existing.checksum != skill_checksum(skill):
            raise SkillUnavailableError("已注册售后 Skill 的内容发生变化，必须发布新版本。")
        return
    db.add(skill)
    db.commit()


def require_active_skill(db: Session, skill_key: str, roles: list[str]) -> SkillVersion:
    skill = db.scalar(
        select(SkillVersion)
        .where(SkillVersion.skill_key == skill_key, SkillVersion.is_active.is_(True))
        .order_by(SkillVersion.created_at.desc(), SkillVersion.id.desc())
        .limit(1)
    )
    if skill is None:
        raise SkillUnavailableError(f"Skill {skill_key} 不可用或未启用。")
    if skill.checksum != skill_checksum(skill):
        raise SkillUnavailableError(f"Skill {skill_key} 的校验和不一致，已停止执行。")
    required_roles = set(skill.manifest["required_roles"])
    if not required_roles.intersection(roles):
        raise SkillAuthorizationError(f"当前角色无权使用 Skill {skill_key}。")
    return skill


def serialize_skill(skill: SkillVersion) -> dict:
    return {
        "id": skill.id,
        "skill_key": skill.skill_key,
        "version": skill.version,
        "description": skill.description,
        "entrypoint": skill.entrypoint,
        "required_roles": skill.manifest["required_roles"],
        "tools": skill.manifest["tools"],
        "references": skill.manifest["references"],
        "plan": PlanSpec.model_validate(skill.manifest["plan"]).model_dump(mode="json"),
        "checksum": skill.checksum,
        "is_active": skill.is_active,
        "created_at": skill.created_at,
    }
