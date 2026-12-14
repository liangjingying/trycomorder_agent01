import asyncio
import contextlib
import logging
import threading
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from app.config import settings
from app.db import SessionLocal
from app.models import Task
from app.services.cancellation import current_task_cancellation
from app.services.telemetry import mark_task_failed, observed_span
from app.services.worker_coordination import WorkerCoordinationUnavailable, get_worker_coordinator


logger = logging.getLogger(__name__)
current_worker_id: ContextVar[str | None] = ContextVar("current_worker_id", default=None)
current_worker_owner: ContextVar[str | None] = ContextVar("current_worker_owner", default=None)


class WorkerLeaseLostError(Exception):
    pass


def ensure_worker_coordination(task_id: str) -> None:
    owner = current_worker_owner.get()
    if owner is not None:
        get_worker_coordinator().assert_owner(task_id, owner)


class PersistentWorker:
    def __init__(self, runner: Callable[[str, bool], None], worker_id: str | None = None):
        self.id = worker_id or f"worker-{uuid.uuid4()}"
        self.runner = runner
        self.owner = f"{self.id}:{uuid.uuid4()}"
        self._jobs: dict[str, asyncio.Task] = {}
        self._coordination_errors: dict[str, WorkerCoordinationUnavailable] = {}
        self._poll_job: asyncio.Task | None = None
        self._stopping = False

    @property
    def is_running(self) -> bool:
        return self._poll_job is not None and not self._poll_job.done()

    def recoverable_task_ids(self) -> list[str]:
        now = datetime.now(timezone.utc)
        with SessionLocal() as db:
            return list(
                db.scalars(
                    select(Task.id)
                    .where(
                        Task.status.in_(["queued", "running"]),
                        or_(Task.lease_expires_at.is_(None), Task.lease_expires_at <= now),
                    )
                    .order_by(Task.created_at)
                ).all()
            )

    def claim_task(self, task_id: str) -> bool:
        coordinator = get_worker_coordinator()
        if not coordinator.acquire(task_id, self.owner, settings.worker_lease_seconds):
            return False
        now = datetime.now(timezone.utc)
        try:
            with SessionLocal() as db:
                result = db.execute(
                    update(Task)
                    .where(
                        Task.id == task_id,
                        Task.status.in_(["queued", "running"]),
                        or_(Task.lease_expires_at.is_(None), Task.lease_expires_at <= now),
                    )
                    .values(
                        status="running",
                        worker_id=self.id,
                        lease_expires_at=now + timedelta(seconds=settings.worker_lease_seconds),
                        worker_attempts=Task.worker_attempts + 1,
                    )
                )
                db.commit()
                claimed = result.rowcount == 1
        except Exception:
            coordinator.release(task_id, self.owner)
            raise
        if not claimed:
            coordinator.release(task_id, self.owner)
        return claimed

    def renew_lease(self, task_id: str) -> bool:
        coordinator = get_worker_coordinator()
        if coordinator.cancellation_requested(task_id):
            return False
        if not coordinator.renew(task_id, self.owner, settings.worker_lease_seconds):
            return False
        with SessionLocal() as db:
            result = db.execute(
                update(Task)
                .where(Task.id == task_id, Task.worker_id == self.id, Task.status == "running")
                .values(lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=settings.worker_lease_seconds))
            )
            db.commit()
            renewed = result.rowcount == 1
        if not renewed:
            coordinator.release(task_id, self.owner)
        return renewed

    def release_task(self, task_id: str) -> None:
        with SessionLocal() as db:
            db.execute(
                update(Task)
                .where(Task.id == task_id, Task.worker_id == self.id)
                .values(worker_id=None, lease_expires_at=None)
            )
            db.commit()
        try:
            get_worker_coordinator().release(task_id, self.owner)
        except WorkerCoordinationUnavailable:
            logger.exception("Failed to release Redis lease for task %s; waiting for TTL", task_id)

    async def start(self) -> None:
        if self.is_running:
            return
        self._stopping = False
        self._poll_job = asyncio.create_task(self._poll_loop(), name=f"{self.id}-poll")

    async def stop(self) -> None:
        self._stopping = True
        if self._poll_job is not None:
            self._poll_job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_job
            self._poll_job = None
        if self._jobs:
            await asyncio.gather(*list(self._jobs.values()))

    async def execute(self, task_id: str) -> None:
        if not self.claim_task(task_id):
            return
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            resume = bool(task and task.confirmation_key)
            trace_id = task.trace_id if task else None
            trace_parent_span_id = task.trace_parent_span_id if task else None
        token = current_worker_id.set(self.id)
        owner_token = current_worker_owner.set(self.owner)
        cancellation = threading.Event()
        cancellation_token = current_task_cancellation.set(cancellation)
        self._coordination_errors.pop(task_id, None)
        heartbeat = asyncio.create_task(self._heartbeat(task_id, cancellation))
        with observed_span(
            "worker.execute",
            trace_id=trace_id,
            parent_span_id=trace_parent_span_id,
            attributes={
                "app.task_id": task_id,
                "app.component": "worker",
                "worker.id": self.id,
                "task.resume": resume,
            },
        ) as span:
            try:
                await asyncio.to_thread(self.runner, task_id, resume)
                coordination_error = self._coordination_errors.get(task_id)
                if coordination_error is not None:
                    raise coordination_error
                with SessionLocal() as db:
                    task = db.get(Task, task_id)
                    if task is not None and task.status == "failed":
                        mark_task_failed(span, task.error or "任务执行失败。")
            except Exception as exc:
                from app.services.workflow import TERMINAL_STATUSES, fail_task

                with SessionLocal() as db:
                    task = db.get(Task, task_id)
                    if task and task.worker_id == self.id and task.status not in TERMINAL_STATUSES:
                        fail_task(db, task, f"Worker 执行异常：{exc}")
                raise
            finally:
                cancellation.set()
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat
                self.release_task(task_id)
                self._coordination_errors.pop(task_id, None)
                current_task_cancellation.reset(cancellation_token)
                current_worker_owner.reset(owner_token)
                current_worker_id.reset(token)

    async def _heartbeat(self, task_id: str, cancellation: threading.Event) -> None:
        interval = max(0.02, min(settings.worker_lease_seconds / 3, 5.0))
        while True:
            try:
                if not self.renew_lease(task_id):
                    cancellation.set()
                    return
            except WorkerCoordinationUnavailable as exc:
                cancellation.set()
                self._coordination_errors[task_id] = exc
                logger.exception("Redis lease heartbeat failed for task %s", task_id)
                return
            await asyncio.sleep(interval)

    async def _poll_loop(self) -> None:
        while not self._stopping:
            try:
                for task_id in self.recoverable_task_ids():
                    if task_id not in self._jobs:
                        job = asyncio.create_task(self.execute(task_id), name=f"{self.id}-{task_id}")
                        self._jobs[task_id] = job
                        job.add_done_callback(lambda _, key=task_id: self._jobs.pop(key, None))
            except Exception:
                logger.exception("Persistent worker poll failed")
            await asyncio.sleep(settings.worker_poll_interval_seconds)
