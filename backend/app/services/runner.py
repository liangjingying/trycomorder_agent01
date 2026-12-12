from app.config import settings
from app.db import SessionLocal
from app.models import Task
from app.services.graph_workflow import run_graph_task
from app.services.telemetry import mark_task_failed, observed_span
from app.services.workflow import run_task as run_legacy_task


def run_task(task_id: str, resume: bool = False) -> None:
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        if task is None:
            return
        trace_id = task.trace_id
    with observed_span(
        "orchestrator.run",
        trace_id=trace_id,
        attributes={"app.task_id": task_id, "app.component": "orchestrator", "task.resume": resume},
    ) as span:
        if settings.orchestrator == "langgraph":
            run_graph_task(task_id, resume)
        else:
            run_legacy_task(task_id, resume)
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            if task is not None and task.status == "failed":
                mark_task_failed(span, task.error or "任务执行失败。")
