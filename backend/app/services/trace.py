from math import ceil

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditLog, Event, Task, ToolCall
from app.schemas import (
    FailureComponentOut,
    RecentFailureOut,
    TaskTraceOut,
    TraceAuditOut,
    TraceOverviewOut,
    TraceSpanOut,
)
from app.services.tasks import TERMINAL_STATUSES, as_utc


def get_task_trace(db: Session, task: Task) -> TaskTraceOut:
    events = db.scalars(select(Event).where(Event.task_id == task.id).order_by(Event.seq)).all()
    calls = db.scalars(select(ToolCall).where(ToolCall.task_id == task.id).order_by(ToolCall.created_at)).all()
    audits = db.scalars(select(AuditLog).where(AuditLog.task_id == task.id).order_by(AuditLog.created_at)).all()
    tool_ends = {
        event.payload.get("call_id"): event.created_at
        for event in events
        if event.type in {"TOOL_FINISHED", "TOOL_CANCELLED"} and event.payload.get("call_id")
    }
    spans = [
        TraceSpanOut(
            id=f"event-{event.id}",
            kind="event",
            name=event.type,
            component="orchestrator",
            status="error" if event.type == "FAILED" else "cancelled" if event.type in {"CANCELLED", "HANDED_OFF"} else "ok",
            started_at=event.created_at,
            ended_at=event.created_at,
            duration_ms=0,
            details={"seq": event.seq, **event.payload},
        )
        for event in events
    ]
    failed_components = []
    for call in calls:
        ended_at = tool_ends.get(call.id)
        duration_ms = None
        if ended_at is not None:
            duration_ms = max(0, int((as_utc(ended_at) - as_utc(call.created_at)).total_seconds() * 1000))
        status = "ok" if call.status == "finished" else "cancelled" if call.status == "cancelled" else "running" if call.status == "called" else "error"
        if status == "error":
            failed_components.append(f"tool:{call.tool}")
        spans.append(
            TraceSpanOut(
                id=f"tool-{call.id}",
                kind="tool",
                name=call.tool,
                component="tool",
                status=status,
                started_at=call.created_at,
                ended_at=ended_at,
                duration_ms=duration_ms,
                details={"idempotency_key": call.idempotency_key, "error": call.error},
            )
        )
    if task.status == "failed" and not failed_components:
        failed_components = ["orchestrator"]
    spans.sort(key=lambda span: (as_utc(span.started_at), span.kind, span.id))
    return TaskTraceOut(
        task_id=task.id,
        trace_id=task.trace_id,
        status=task.status,
        spans=spans,
        audit=[TraceAuditOut.model_validate(record) for record in audits],
        failed_components=failed_components,
    )


def percentile_nearest_rank(values: list[int], percentile: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil(len(ordered) * percentile) - 1)]


def get_trace_overview(db: Session, tenant_id: str, limit: int) -> TraceOverviewOut:
    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.tenant_id == tenant_id)
            .order_by(Task.created_at.desc())
            .limit(limit)
        ).all()
    )
    task_ids = [task.id for task in tasks]
    by_status = {status: 0 for status in ["queued", "running", "waiting_confirmation", "completed", "failed", "cancelled", "handed_off"]}
    for task in tasks:
        by_status[task.status] = by_status.get(task.status, 0) + 1
    durations = [
        max(0, int((as_utc(task.updated_at) - as_utc(task.created_at)).total_seconds() * 1000))
        for task in tasks
        if task.status in TERMINAL_STATUSES
    ]
    tool_rows = []
    if task_ids:
        tool_rows = db.execute(
            select(ToolCall.tool, ToolCall.status, func.count(ToolCall.id))
            .where(ToolCall.task_id.in_(task_ids))
            .group_by(ToolCall.tool, ToolCall.status)
        ).all()
    component_counts: dict[str, int] = {}
    failed_calls = []
    if task_ids:
        failed_calls = db.scalars(
            select(ToolCall).where(ToolCall.task_id.in_(task_ids), ToolCall.status.in_(["failed", "timed_out"]))
        ).all()
    components_by_task: dict[str, list[str]] = {}
    for call in failed_calls:
        component = f"tool:{call.tool}"
        component_counts[component] = component_counts.get(component, 0) + 1
        components_by_task.setdefault(call.task_id, []).append(component)
    for task in tasks:
        if task.status == "failed" and task.id not in components_by_task:
            component_counts["orchestrator"] = component_counts.get("orchestrator", 0) + 1
    failed_components = [
        FailureComponentOut(component=component, count=count)
        for component, count in sorted(component_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    recent_failures = []
    for task in (item for item in tasks if item.status == "failed"):
        components = components_by_task.get(task.id, [])
        recent_failures.append(
            RecentFailureOut(
                task_id=task.id,
                trace_id=task.trace_id,
                goal=task.goal,
                error=task.error,
                failed_components=components or ["orchestrator"],
                updated_at=task.updated_at,
            )
        )
        if len(recent_failures) == 5:
            break
    return TraceOverviewOut(
        window_size=len(tasks),
        total_tasks=len(tasks),
        by_status=by_status,
        completion_rate=round(by_status.get("completed", 0) / len(tasks), 4) if tasks else 0,
        tool_calls=sum(count for _, _, count in tool_rows),
        tool_failures=sum(count for _, status, count in tool_rows if status in {"failed", "timed_out"}),
        avg_duration_ms=round(sum(durations) / len(durations)) if durations else None,
        p50_duration_ms=percentile_nearest_rank(durations, 0.5),
        p95_duration_ms=percentile_nearest_rank(durations, 0.95),
        failed_components=failed_components,
        recent_failures=recent_failures,
    )
