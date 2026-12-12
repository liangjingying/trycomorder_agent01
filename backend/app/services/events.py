from datetime import timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Event, Task


def emit(db: Session, task_id: str, event_type: str, payload: dict | None = None) -> Event:
    statement = update(Task).where(Task.id == task_id).values(event_seq=Task.event_seq + 1)
    if db.get_bind().dialect.update_returning:
        seq = db.execute(statement.returning(Task.event_seq)).scalar_one()
    else:
        db.execute(statement)
        seq = db.execute(select(Task.event_seq).where(Task.id == task_id)).scalar_one()
    event = Event(task_id=task_id, seq=seq, type=event_type, payload=payload or {})
    db.add(event)
    db.flush()
    return event


def to_ag_ui_event(event: Event, trace_id: str | None = None) -> dict:
    payload = event.payload or {}
    created_at = event.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    base = {
        "timestamp": int(created_at.timestamp() * 1000),
        "trace_id": trace_id or event.task_id,
        "raw_event": {"type": event.type, "payload": payload},
    }
    if event.type == "RUN_STARTED":
        return {**base, "type": "RUN_STARTED", "thread_id": event.task_id, "run_id": event.task_id}
    if event.type == "PLAN_UPDATED":
        return {**base, "type": "STATE_SNAPSHOT", "snapshot": {"plan": payload.get("plan")}}
    if event.type in {"TOOL_CALLED", "TOOL_FINISHED"}:
        tool_call_id = payload.get(
            "call_id",
            f"{event.task_id}:{payload.get('step', 'unknown')}:{payload.get('tool', 'unknown')}",
        )
        if event.type == "TOOL_CALLED":
            return {
                **base,
                "type": "TOOL_CALL_START",
                "tool_call_id": tool_call_id,
                "tool_call_name": payload.get("tool", "unknown"),
                "parent_run_id": event.task_id,
            }
        return {**base, "type": "TOOL_CALL_END", "tool_call_id": tool_call_id}
    if event.type == "COMPLETED":
        return {
            **base,
            "type": "RUN_FINISHED",
            "thread_id": event.task_id,
            "run_id": event.task_id,
            "result": payload,
        }
    if event.type in {"CANCELLED", "HANDED_OFF"}:
        status = "cancelled" if event.type == "CANCELLED" else "handed_off"
        return {
            **base,
            "type": "RUN_FINISHED",
            "thread_id": event.task_id,
            "run_id": event.task_id,
            "result": {"status": status, **payload},
        }
    if event.type == "FAILED":
        return {**base, "type": "RUN_ERROR", "message": payload.get("message", "任务执行失败。")}
    return {**base, "type": "CUSTOM", "name": event.type.lower(), "value": payload}
