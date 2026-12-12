import asyncio
import json
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Literal

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api_auth import get_current_user, get_owned_task, oauth2_scheme, require_roles
from app.config import settings
from app.db import SessionLocal, engine, get_db
from app.migration import prepare_database
from app.models import Artifact, AuditLog, Event, Order, SkillVersion, Step, Task, User, utcnow
from app.schemas import (
    ConfirmTaskRequest,
    CreateTaskRequest,
    HandoffTaskRequest,
    KnowledgeActivationRequest,
    KnowledgeDocumentCreate,
    KnowledgeDocumentOut,
    KnowledgeSearchRequest,
    OrderOut,
    RetryTaskRequest,
    TaskOut,
    TaskTraceOut,
    TraceOverviewOut,
)
from app.services.artifacts import (
    ArtifactStorageError,
    prepare_artifact_storage,
    read_artifact,
)
from app.services.audit import audit
from app.services.auth import (
    RefreshTokenError,
    RefreshTokenReplay,
    create_access_token,
    create_refresh_session,
    login_lockout_remaining,
    record_login_failure,
    reset_login_failures,
    revoke_refresh_family,
    revoke_token,
    rotate_refresh_token,
    seed_users,
    verify_password,
)
from app.services.auth_state import (
    AuthStateUnavailable,
    prepare_auth_state,
    shutdown_auth_state,
)
from app.services.demo_data import seed_demo_data
from app.services.embeddings import get_embedding_adapter
from app.services.events import emit, to_ag_ui_event
from app.services.knowledge_admin import (
    KnowledgeAdminError,
    KnowledgeDocumentNotFound,
    KnowledgeValidationError,
    create_document,
    list_documents,
    preview_search,
    set_document_active,
)
from app.services.knowledge_data import seed_knowledge
from app.services.planner import route_goal
from app.services.runner import run_task
from app.services.skills import (
    AFTER_SALES_SKILL_KEY,
    SkillAuthorizationError,
    SkillUnavailableError,
    require_active_skill,
    seed_skills,
    serialize_skill,
)
from app.services.tasks import get_task_detail
from app.services.telemetry import configure_telemetry, observed_span, shutdown_telemetry, telemetry_status
from app.services.tools import list_tool_definitions
from app.services.trace import get_task_trace, get_trace_overview
from app.services.worker import PersistentWorker
from app.services.worker_coordination import (
    WorkerCoordinationUnavailable,
    notify_task_cancellation,
    prepare_worker_coordination,
    shutdown_worker_coordination,
)
from app.services.workflow import TERMINAL_STATUSES


worker = PersistentWorker(run_task)


async def lifespan(_: FastAPI):
    configure_telemetry()
    prepare_database()
    prepare_auth_state()
    prepare_worker_coordination()
    prepare_artifact_storage()
    with SessionLocal() as db:
        seed_users(db)
        seed_demo_data(db)
        seed_knowledge(db, get_embedding_adapter(settings))
        seed_skills(db)
    if settings.worker_mode == "embedded":
        await worker.start()
    try:
        yield
    finally:
        await worker.stop()
        shutdown_worker_coordination()
        shutdown_auth_state()
        shutdown_telemetry()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    if request.url.path.startswith("/v1/auth/"):
        response.headers["Cache-Control"] = "no-store"
    if settings.security_hsts_enabled:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(ArtifactStorageError)
def artifact_storage_unavailable(_: Request, exc: ArtifactStorageError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
        headers={"Retry-After": "1"},
    )


@app.exception_handler(AuthStateUnavailable)
def auth_state_unavailable(_: Request, exc: AuthStateUnavailable) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
        headers={"Retry-After": "1"},
    )


@app.exception_handler(WorkerCoordinationUnavailable)
def worker_coordination_unavailable(_: Request, exc: WorkerCoordinationUnavailable) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
        headers={"Retry-After": "1"},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def user_out(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "tenant_id": user.tenant_id,
        "roles": user.roles,
    }


def set_refresh_cookie(response: Response, token: str, expires_at: datetime) -> None:
    response.set_cookie(
        settings.auth_cookie_name,
        token,
        max_age=max(1, int((expires_at - datetime.now(timezone.utc)).total_seconds())),
        expires=expires_at,
        path="/v1/auth",
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="strict",
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(settings.auth_cookie_name, path="/v1/auth", httponly=True)


def require_after_sales_skill(db: Session, user: User) -> None:
    try:
        require_active_skill(db, AFTER_SALES_SKILL_KEY, user.roles)
    except SkillAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except SkillUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "database": engine.dialect.name,
        "orchestrator": settings.orchestrator,
        "business_adapter": settings.business_adapter,
        "model_provider": settings.model_provider,
        "model_configured": bool(settings.model_name),
        "auth": "oauth2-password-jwt",
        "auth_state": settings.auth_state_provider,
        "artifact_storage": settings.artifact_storage_provider,
        "telemetry": telemetry_status(),
        "worker": {
            "mode": settings.worker_mode,
            "id": worker.id if settings.worker_mode == "embedded" else None,
            "running": worker.is_running if settings.worker_mode == "embedded" else None,
            "queue": f"persistent-{engine.dialect.name}",
            "coordination": settings.worker_coordination_provider,
        },
    }


@app.post("/v1/auth/token")
def login(
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    remaining = login_lockout_remaining(db, form.username)
    if remaining is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"登录失败次数过多，账号已临时锁定，请 {remaining} 秒后重试。",
            headers={"Retry-After": str(remaining)},
        )
    user = db.scalar(select(User).where(User.username == form.username))
    if user is None or not user.is_active or not verify_password(form.password, user.password_hash):
        record_login_failure(db, form.username)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误。",
            headers={"WWW-Authenticate": "Bearer"},
        )
    reset_login_failures(db, form.username)
    refresh_token, family_id, refresh_expires_at = create_refresh_session(db, user)
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="auth.login",
        resource_type="user",
        resource_id=user.id,
        details={"family_id": family_id},
    )
    db.commit()
    set_refresh_cookie(response, refresh_token, refresh_expires_at)
    return {
        "access_token": create_access_token(user, family_id, refresh_expires_at),
        "token_type": "bearer",
        "expires_in": settings.jwt_expire_minutes * 60,
        "user": user_out(user),
    }


@app.post("/v1/auth/refresh")
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    token = request.cookies.get(settings.auth_cookie_name)
    if not token:
        response.status_code = status.HTTP_401_UNAUTHORIZED
        clear_refresh_cookie(response)
        return {"detail": "缺少刷新登录状态，请重新登录。"}
    try:
        user, replacement, family_id, refresh_expires_at = rotate_refresh_token(db, token)
    except RefreshTokenReplay as exc:
        user = db.get(User, exc.user_id)
        if user is not None:
            audit(
                db,
                tenant_id=user.tenant_id,
                user_id=user.id,
                action="auth.refresh_replay",
                resource_type="user",
                resource_id=user.id,
                details={"family_id": exc.family_id},
            )
        db.commit()
        response.status_code = status.HTTP_401_UNAUTHORIZED
        clear_refresh_cookie(response)
        return {"detail": str(exc)}
    except RefreshTokenError as exc:
        db.commit()
        response.status_code = status.HTTP_401_UNAUTHORIZED
        clear_refresh_cookie(response)
        return {"detail": str(exc)}
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="auth.refresh",
        resource_type="user",
        resource_id=user.id,
        details={"family_id": family_id},
    )
    db.commit()
    set_refresh_cookie(response, replacement, refresh_expires_at)
    return {
        "access_token": create_access_token(user, family_id, refresh_expires_at),
        "token_type": "bearer",
        "expires_in": settings.jwt_expire_minutes * 60,
        "user": user_out(user),
    }


@app.post("/v1/auth/logout")
def logout(
    response: Response,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    revoke_token(db, payload["jti"], datetime.fromtimestamp(payload["exp"], timezone.utc))
    if payload.get("sid") and payload.get("s_exp"):
        revoke_refresh_family(
            db,
            payload["sid"],
            datetime.fromtimestamp(payload["s_exp"], timezone.utc),
        )
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="auth.logout",
        resource_type="user",
        resource_id=user.id,
    )
    db.commit()
    clear_refresh_cookie(response)
    return {"status": "logged_out"}


@app.get("/v1/auth/me")
def me(user: User = Depends(get_current_user)) -> dict:
    return user_out(user)


@app.get("/v1/orders", response_model=list[OrderOut])
def list_orders(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[Order]:
    return list(db.scalars(select(Order).where(Order.tenant_id == user.tenant_id).order_by(Order.id)).all())


@app.get("/v1/tools")
def list_tools(user: User = Depends(get_current_user)) -> list[dict]:
    return list_tool_definitions()


@app.get("/v1/skills")
def list_skills(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    skills = db.scalars(
        select(SkillVersion).order_by(SkillVersion.skill_key, SkillVersion.created_at.desc())
    ).all()
    return [serialize_skill(skill) for skill in skills]


@app.get("/v1/knowledge/documents", response_model=list[KnowledgeDocumentOut])
def list_knowledge_documents(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    return list_documents(db, user)


@app.post("/v1/knowledge/documents", response_model=list[KnowledgeDocumentOut], status_code=status.HTTP_201_CREATED)
def create_knowledge_document(
    request: KnowledgeDocumentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("office")),
) -> list[dict]:
    try:
        return create_document(db, request, user)
    except KnowledgeAdminError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KnowledgeValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/v1/knowledge/documents/{document_id}/activation", response_model=list[KnowledgeDocumentOut])
def activate_knowledge_document(
    document_id: str,
    request: KnowledgeActivationRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("office")),
) -> list[dict]:
    try:
        return set_document_active(db, document_id, request.is_active, user)
    except KnowledgeDocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/v1/knowledge/search", response_model=list[dict])
def search_knowledge_documents(
    request: KnowledgeSearchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    return preview_search(db, request, user)


@app.post("/v1/tasks", response_model=TaskOut, status_code=status.HTTP_202_ACCEPTED)
def create_task(
    request: CreateTaskRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TaskOut:
    if route_goal(request.goal) == "after_sales":
        if not set(user.roles).intersection({"customer_service", "office"}):
            raise HTTPException(status_code=403, detail="只读角色不能创建需要退货写操作的售后任务。")
        require_after_sales_skill(db, user)
    task = Task(goal=request.goal, tenant_id=user.tenant_id, user_id=user.id)
    db.add(task)
    db.flush()
    with observed_span(
        "api.tasks.create",
        trace_id=task.trace_id,
        new_root=True,
        attributes={
            "app.task_id": task.id,
            "app.component": "api",
            "app.tenant_id": task.tenant_id,
        },
    ) as span:
        span_context = span.get_span_context()
        if span_context.is_valid:
            task.trace_id = str(uuid.UUID(int=span_context.trace_id))
            task.trace_parent_span_id = f"{span_context.span_id:016x}"
            span.set_attribute("app.trace_id", task.trace_id)
        audit(
            db,
            tenant_id=user.tenant_id,
            user_id=user.id,
            task_id=task.id,
            action="task.create",
            resource_type="task",
            resource_id=task.id,
            details={"route": route_goal(request.goal)},
        )
        db.commit()
        db.refresh(task)
        return get_task_detail(db, task)


@app.get("/v1/tasks", response_model=list[TaskOut])
def list_tasks(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[TaskOut]:
    tasks = db.scalars(
        select(Task).where(Task.tenant_id == user.tenant_id).order_by(Task.created_at.desc()).limit(30)
    ).all()
    return [get_task_detail(db, task) for task in tasks]


@app.get("/v1/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskOut:
    return get_task_detail(db, get_owned_task(db, task_id, user))


@app.post("/v1/tasks/{task_id}/confirm", response_model=TaskOut)
def confirm_task(
    task_id: str,
    request: ConfirmTaskRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("customer_service", "office")),
) -> TaskOut:
    task = get_owned_task(db, task_id, user)
    if task.confirmation_key == request.idempotency_key:
        return get_task_detail(db, task)
    if task.status != "waiting_confirmation":
        raise HTTPException(status_code=409, detail="任务当前不需要确认，请刷新状态。")

    result = db.execute(
        update(Task)
        .where(
            Task.id == task_id,
            Task.tenant_id == user.tenant_id,
            Task.status == "waiting_confirmation",
            Task.confirmation_key.is_(None),
        )
        .values(
            status="queued" if request.confirmed else "cancelled",
            confirmation_key=request.idempotency_key,
            confirmation_preview=None if not request.confirmed else task.confirmation_preview,
            cancel_requested_at=None if request.confirmed else utcnow(),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        task = get_owned_task(db, task_id, user)
        if task.confirmation_key == request.idempotency_key:
            return get_task_detail(db, task)
        raise HTTPException(status_code=409, detail="任务当前不需要确认，请刷新状态。")

    if request.confirmed:
        emit(db, task_id, "CONFIRMED", {"confirmed": True})
    else:
        step = db.scalar(select(Step).where(Step.task_id == task_id, Step.position == 3))
        if step:
            step.status = "skipped"
            step.output = {"reason": "用户取消了退货预约。"}
        emit(db, task_id, "CANCELLED", {"reason": "用户拒绝了高风险操作。"})
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        task_id=task_id,
        action="task.confirm" if request.confirmed else "task.reject",
        resource_type="task",
        resource_id=task_id,
        details={"confirmed": request.confirmed},
    )
    db.commit()
    if not request.confirmed:
        notify_task_cancellation(task_id)
    db.expire_all()
    return get_task_detail(db, get_owned_task(db, task_id, user))


@app.post("/v1/tasks/{task_id}/cancel", response_model=TaskOut)
def cancel_task(task_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskOut:
    task = get_owned_task(db, task_id, user)
    if task.user_id != user.id and "office" not in user.roles:
        raise HTTPException(status_code=403, detail="只能取消自己的任务，或由办公角色接管取消。")
    if task.status not in TERMINAL_STATUSES:
        task.status = "cancelled"
        task.cancel_requested_at = utcnow()
        task.confirmation_preview = None
        emit(db, task_id, "CANCELLED", {"reason": "用户取消了任务。"})
        audit(
            db,
            tenant_id=user.tenant_id,
            user_id=user.id,
            task_id=task.id,
            action="task.cancel",
            resource_type="task",
            resource_id=task.id,
        )
        db.commit()
        notify_task_cancellation(task_id)
    return get_task_detail(db, task)


@app.post("/v1/tasks/{task_id}/retry", response_model=TaskOut, status_code=status.HTTP_202_ACCEPTED)
def retry_task(
    task_id: str,
    request: RetryTaskRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TaskOut:
    task = get_owned_task(db, task_id, user)
    existing = db.scalar(
        select(Task).where(Task.retry_of_id == task.id, Task.retry_request_key == request.idempotency_key)
    )
    if existing is not None:
        return get_task_detail(db, existing)
    if task.status != "failed":
        raise HTTPException(status_code=409, detail="只有失败任务可以人工重试。")
    if "补偿失败" in (task.error or ""):
        raise HTTPException(status_code=409, detail="补偿失败任务必须先转人工核查，不能直接重试。")
    route = route_goal(task.goal)
    if route == "after_sales":
        if not set(user.roles).intersection({"customer_service", "office"}):
            raise HTTPException(status_code=403, detail="只读角色不能重试需要退货写操作的售后任务。")
        require_after_sales_skill(db, user)

    replacement = Task(
        goal=task.goal,
        tenant_id=user.tenant_id,
        user_id=user.id,
        retry_of_id=task.id,
        retry_request_key=request.idempotency_key,
        retry_attempt=(task.retry_attempt or 1) + 1,
    )
    db.add(replacement)
    db.flush()
    emit(db, task.id, "RETRIED", {"new_task_id": replacement.id, "retry_attempt": replacement.retry_attempt})
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        task_id=task.id,
        action="task.retry",
        resource_type="task",
        resource_id=task.id,
        details={"new_task_id": replacement.id, "idempotency_key": request.idempotency_key},
    )
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        task_id=replacement.id,
        action="task.create",
        resource_type="task",
        resource_id=replacement.id,
        details={"route": route, "retry_of_id": task.id},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(Task).where(Task.retry_of_id == task.id, Task.retry_request_key == request.idempotency_key)
        )
        if existing is not None:
            return get_task_detail(db, existing)
        raise
    return get_task_detail(db, replacement)


@app.post("/v1/tasks/{task_id}/handoff", response_model=TaskOut)
def handoff_task(
    task_id: str,
    request: HandoffTaskRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("customer_service", "office")),
) -> TaskOut:
    task = get_owned_task(db, task_id, user)
    if task.status == "handed_off":
        return get_task_detail(db, task)
    if task.status == "completed":
        raise HTTPException(status_code=409, detail="已完成任务无需人工接管。")

    handed_off_at = utcnow()
    task.status = "handed_off"
    task.cancel_requested_at = handed_off_at
    task.confirmation_preview = None
    handoff = {
        "user_id": user.id,
        "display_name": user.display_name,
        "reason": request.reason,
        "created_at": handed_off_at.isoformat(),
    }
    task.context = {**(task.context or {}), "handoff": handoff}
    steps = db.scalars(select(Step).where(Step.task_id == task.id, Step.status == "pending")).all()
    for step in steps:
        step.status = "skipped"
        step.output = {"reason": "任务已转人工，Agent 不再执行该步骤。"}
    emit(db, task.id, "HANDED_OFF", handoff)
    audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        task_id=task.id,
        action="task.handoff",
        resource_type="task",
        resource_id=task.id,
        details=handoff,
    )
    db.commit()
    notify_task_cancellation(task_id)
    return get_task_detail(db, task)


@app.get("/v1/tasks/{task_id}/artifacts")
def list_artifacts(
    task_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    get_owned_task(db, task_id, user)
    artifacts = db.scalars(select(Artifact).where(Artifact.task_id == task_id)).all()
    return [
        {"id": artifact.id, "kind": artifact.kind, "title": artifact.title, "created_at": artifact.created_at}
        for artifact in artifacts
    ]


@app.get("/v1/artifacts/{artifact_id}/download", response_class=PlainTextResponse)
def download_artifact(
    artifact_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> PlainTextResponse:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="产物不存在。")
    get_owned_task(db, artifact.task_id, user)
    return PlainTextResponse(
        read_artifact(artifact),
        headers={"Content-Disposition": f'attachment; filename="{artifact.id}.md"'},
    )


@app.get("/v1/audit")
def list_audit_logs(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("customer_service", "office")),
) -> list[dict]:
    records = db.scalars(
        select(AuditLog).where(AuditLog.tenant_id == user.tenant_id).order_by(AuditLog.created_at.desc()).limit(100)
    ).all()
    return [
        {
            "id": record.id,
            "task_id": record.task_id,
            "user_id": record.user_id,
            "action": record.action,
            "resource_type": record.resource_type,
            "resource_id": record.resource_id,
            "details": record.details,
            "created_at": record.created_at,
        }
        for record in records
    ]


@app.get("/v1/trace/overview", response_model=TraceOverviewOut)
def trace_overview(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TraceOverviewOut:
    return get_trace_overview(db, user.tenant_id, limit)


@app.get("/v1/tasks/{task_id}/trace", response_model=TaskTraceOut)
def task_trace(
    task_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TaskTraceOut:
    return get_task_trace(db, get_owned_task(db, task_id, user))


@app.get("/v1/tasks/{task_id}/events")
async def stream_events(
    task_id: str,
    request: Request,
    after: int = Query(default=0, ge=0),
    event_format: Literal["legacy", "ag_ui"] = Query(default="legacy", alias="format"),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    with SessionLocal() as db:
        trace_id = get_owned_task(db, task_id, user).trace_id
    last_event_id = int(request.headers.get("last-event-id", after))

    async def generate() -> AsyncGenerator[str, None]:
        last_seq = last_event_id
        idle_rounds = 0
        while True:
            if await request.is_disconnected():
                break
            with SessionLocal() as db:
                events = db.scalars(
                    select(Event).where(Event.task_id == task_id, Event.seq > last_seq).order_by(Event.seq)
                ).all()
                task = db.get(Task, task_id)
                terminal = task is not None and task.status in TERMINAL_STATUSES
                for event in events:
                    event_type = event.type
                    event_data = event.payload
                    if event_format == "ag_ui":
                        mapped = to_ag_ui_event(event, trace_id)
                        event_type = mapped["type"]
                        event_data = mapped
                    payload = json.dumps(event_data, ensure_ascii=False, default=str)
                    yield f"id: {event.seq}\nevent: {event_type}\ndata: {payload}\n\n"
                    last_seq = event.seq
            if terminal and not events:
                break
            idle_rounds += 1
            if idle_rounds >= 30:
                yield ": heartbeat\n\n"
                idle_rounds = 0
            await asyncio.sleep(0.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Trace-ID": trace_id},
    )
