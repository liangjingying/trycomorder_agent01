from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Artifact, AuditLog, Step, Task, ToolCall, utcnow
from app.schemas import ArtifactOut, RunSummaryOut, StepOut, TaskOut
from app.services.artifacts import read_artifact


TERMINAL_STATUSES = {"completed", "failed", "cancelled", "handed_off"}


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def retry_advice(task: Task) -> str | None:
    if task.status != "failed":
        return None
    error = task.error or ""
    if "不存在" in error:
        return "核对订单号后重新创建任务。"
    if "补偿" in error:
        return "预约可能仍然有效，请人工核查预约状态并处理补偿失败。"
    if "超时" in error:
        return "检查业务服务状态后重试；涉及写操作时，先核查权威业务状态。"
    return "查看失败步骤和工具事件，处理失败原因后重新创建任务。"


def get_run_summary(db: Session, task: Task) -> RunSummaryOut:
    calls = db.scalars(select(ToolCall).where(ToolCall.task_id == task.id)).all()
    audit_entries = db.scalar(select(func.count(AuditLog.id)).where(AuditLog.task_id == task.id)) or 0
    last_audit_action = db.scalar(
        select(AuditLog.action)
        .where(AuditLog.task_id == task.id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    ended_at = task.updated_at if task.status in TERMINAL_STATUSES else utcnow()
    duration_ms = max(0, int((as_utc(ended_at) - as_utc(task.created_at)).total_seconds() * 1000))
    failed_components = [f"tool:{call.tool}" for call in calls if call.status in {"failed", "timed_out"}]
    if task.status == "failed" and not failed_components:
        failed_components = ["orchestrator"]
    return RunSummaryOut(
        duration_ms=duration_ms,
        tool_calls=len(calls),
        tools_finished=sum(call.status == "finished" for call in calls),
        tools_failed=sum(call.status == "failed" for call in calls),
        tools_timed_out=sum(call.status == "timed_out" for call in calls),
        audit_entries=audit_entries,
        last_audit_action=last_audit_action,
        worker_attempts=task.worker_attempts,
        cost_metered=False,
        cost_amount=None,
        retry_advice=retry_advice(task),
        failed_components=failed_components,
    )


def get_task_detail(db: Session, task: Task) -> TaskOut:
    steps = db.scalars(select(Step).where(Step.task_id == task.id).order_by(Step.position)).all()
    artifacts = db.scalars(
        select(Artifact).where(Artifact.task_id == task.id).order_by(Artifact.created_at)
    ).all()
    detail = TaskOut.model_validate(task)
    detail.steps = [StepOut.model_validate(step) for step in steps]
    detail.artifacts = []
    for artifact in artifacts:
        detail.artifacts.append(
            ArtifactOut(
                id=artifact.id,
                kind=artifact.kind,
                title=artifact.title,
                content=read_artifact(artifact),
                created_at=artifact.created_at,
            )
        )
    detail.summary = get_run_summary(db, task)
    return detail
