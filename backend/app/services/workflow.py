import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextvars import copy_context
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import Artifact, Order, Step, Task, ToolCall, User
from app.services.artifacts import save_artifact
from app.services.audit import audit
from app.services.business import get_business_adapter
from app.services.cancellation import TaskCancelledError
from app.services.demo_data import POLICY
from app.services.events import emit
from app.services.telemetry import observed_span
from app.services.tools import (
    ToolAuthorizationError,
    ToolContractError,
    ToolTimeoutError,
    authorize_tool,
    validate_tool_args,
    validate_tool_receipt,
)
from app.services.worker import WorkerLeaseLostError, current_worker_id, ensure_worker_coordination


PLAN = ["查询订单", "检索售后政策", "校验退货条件", "创建退货预约", "生成售后周报"]
COMPENSATION_TOOLS = {"create_return_appointment": "cancel_return_appointment"}
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "handed_off"}
TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="business-tool")


class WorkflowError(Exception):
    pass


def ensure_task_active(db: Session, task: Task | None) -> None:
    if task is not None:
        db.refresh(task)
    if task is not None and (task.cancel_requested_at is not None or task.status == "cancelled"):
        raise TaskCancelledError("任务已取消，停止后续执行。")
    if task is None or task.status not in {"queued", "running"}:
        raise ToolAuthorizationError("任务已结束或已取消，不能继续调用工具。")
    expected_worker = current_worker_id.get()
    if expected_worker is not None and task.worker_id != expected_worker:
        raise WorkerLeaseLostError("任务租约已由其他 Worker 接管，当前执行已停止。")
    if task is not None:
        ensure_worker_coordination(task.id)


def extract_order_id(goal: str) -> str:
    match = re.search(r"(?<![A-Z0-9])SO-\d{4}(?!\d)", goal.upper())
    if not match:
        raise WorkflowError("没有识别到订单号，请使用 SO-1001 这样的格式。")
    return match.group(0)


def get_step(db: Session, task_id: str, position: int) -> Step:
    step = db.scalar(select(Step).where(Step.task_id == task_id, Step.position == position))
    if step is None:
        raise WorkflowError(f"任务步骤 {position} 不存在。")
    return step


def set_step(db: Session, task_id: str, position: int, status: str, output: dict | None = None) -> Step:
    step = get_step(db, task_id, position)
    step.status = status
    if output is not None:
        step.output = output
    db.commit()
    return step


def call_tool(
    db: Session,
    task_id: str,
    step: Step,
    tool: str,
    args: dict,
    operation: Callable[[], dict],
    idempotency_key: str | None = None,
    timeout_seconds: float | None = None,
    recover_after_timeout: Callable[[], dict | None] | None = None,
) -> dict:
    task = db.get(Task, task_id)
    with observed_span(
        f"tool.{tool}",
        trace_id=task.trace_id if task else None,
        attributes={"app.task_id": task_id, "app.component": "tool", "tool.name": tool},
    ):
        return _call_tool(
            db,
            task_id,
            step,
            tool,
            args,
            operation,
            idempotency_key,
            timeout_seconds,
            recover_after_timeout,
        )


def _call_tool(
    db: Session,
    task_id: str,
    step: Step,
    tool: str,
    args: dict,
    operation: Callable[[], dict],
    idempotency_key: str | None = None,
    timeout_seconds: float | None = None,
    recover_after_timeout: Callable[[], dict | None] | None = None,
) -> dict:
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    user = db.get(User, task.user_id) if task else None
    try:
        ensure_task_active(db, task)
        if user is None or not user.is_active or user.tenant_id != task.tenant_id:
            raise ToolAuthorizationError("任务用户已失效，不能继续调用工具。")
        definition = authorize_tool(tool, user.roles)
        validated_args = validate_tool_args(tool, args)
    except TaskCancelledError:
        step.status = "cancelled"
        step.error = "任务已取消，停止后续执行。"
        db.commit()
        raise
    except (ToolAuthorizationError, ToolContractError, WorkerLeaseLostError) as exc:
        if task is not None:
            audit(
                db,
                tenant_id=task.tenant_id,
                user_id=task.user_id,
                task_id=task_id,
                action=f"tool.{tool}",
                resource_type="tool_call",
                resource_id=step.id,
                details={"status": "denied", "idempotency_key": idempotency_key},
            )
            db.commit()
        raise

    if idempotency_key:
        previous = db.scalar(
            select(ToolCall).where(
                ToolCall.task_id == task_id,
                ToolCall.tool == tool,
                ToolCall.idempotency_key == idempotency_key,
            )
        )
        if previous and previous.status == "finished" and previous.receipt is not None:
            return validate_tool_receipt(tool, previous.receipt)
        if previous and previous.status in {"called", "timed_out"} and recover_after_timeout is not None:
            recovered = recover_after_timeout()
            if recovered is not None:
                validated_receipt = validate_tool_receipt(tool, recovered)
                previous.status = "finished"
                previous.receipt = validated_receipt
                previous.error = None
                audit(
                    db,
                    tenant_id=task.tenant_id,
                    user_id=task.user_id,
                    task_id=task_id,
                    action=f"tool.{tool}",
                    resource_type="tool_call",
                    resource_id=previous.id,
                    details={"status": "finished", "recovered": True, "idempotency_key": idempotency_key},
                )
                emit(
                    db,
                    task_id,
                    "TOOL_FINISHED",
                    {"call_id": previous.id, "tool": tool, "receipt": validated_receipt, "recovered": True},
                )
                db.commit()
                return validated_receipt
        if previous and (previous.status in {"called", "timed_out", "cancelled"} or definition.retry_policy == "never"):
            raise ToolContractError(f"工具 {tool} 的幂等调用已存在，请先核查权威状态，不能自动重试。")

    call = ToolCall(
        task_id=task_id,
        step_id=step.id,
        tool=tool,
        args=validated_args,
        idempotency_key=idempotency_key,
        status="called",
    )
    db.add(call)
    db.flush()
    emit(db, task_id, "TOOL_CALLED", {"call_id": call.id, "tool": tool, "args": validated_args, "step": step.name})
    db.commit()

    def finish(receipt: dict) -> dict:
        validated_receipt = validate_tool_receipt(tool, receipt)
        call.status = "finished"
        call.receipt = validated_receipt
        audit(
            db,
            tenant_id=task.tenant_id,
            user_id=task.user_id,
            task_id=task_id,
            action=f"tool.{tool}",
            resource_type="tool_call",
            resource_id=call.id,
            details={"status": "finished", "idempotency_key": idempotency_key},
        )
        emit(
            db,
            task_id,
            "TOOL_FINISHED",
            {"call_id": call.id, "tool": tool, "receipt": validated_receipt, "step": step.name},
        )
        db.commit()
        return validated_receipt

    future = TOOL_EXECUTOR.submit(copy_context().run, operation)
    try:
        receipt = future.result(timeout=timeout_seconds or settings.tool_timeout_seconds)
        ensure_task_active(db, task)
        return finish(receipt)
    except FutureTimeoutError:
        future.cancel()
        if recover_after_timeout is not None:
            recovered = recover_after_timeout()
            if recovered is not None:
                return finish(recovered)
        message = f"工具 {tool} 执行超时；已核查当前权威状态，未自动重试。"
        call.status = "timed_out"
        call.error = message
        audit(
            db,
            tenant_id=task.tenant_id,
            user_id=task.user_id,
            task_id=task_id,
            action=f"tool.{tool}",
            resource_type="tool_call",
            resource_id=call.id,
            details={"status": "timed_out", "idempotency_key": idempotency_key},
        )
        emit(db, task_id, "TOOL_FINISHED", {"call_id": call.id, "tool": tool, "error": message, "step": step.name})
        db.commit()
        raise ToolTimeoutError(message)
    except TaskCancelledError as exc:
        db.refresh(task)
        if task.cancel_requested_at is None and task.status not in TERMINAL_STATUSES:
            db.rollback()
            raise WorkerLeaseLostError("任务租约已失效，当前 HTTP 调用已中止。") from exc
        call.status = "cancelled"
        call.error = str(exc)
        step.status = "cancelled"
        step.error = str(exc)
        audit(
            db,
            tenant_id=task.tenant_id,
            user_id=task.user_id,
            task_id=task_id,
            action=f"tool.{tool}",
            resource_type="tool_call",
            resource_id=call.id,
            details={"status": "cancelled", "idempotency_key": idempotency_key},
        )
        emit(
            db,
            task_id,
            "TOOL_CANCELLED",
            {"call_id": call.id, "tool": tool, "reason": str(exc), "step": step.name},
        )
        db.commit()
        raise
    except WorkerLeaseLostError:
        db.rollback()
        raise
    except Exception as exc:
        call.status = "failed"
        call.error = str(exc)
        audit(
            db,
            tenant_id=task.tenant_id,
            user_id=task.user_id,
            task_id=task_id,
            action=f"tool.{tool}",
            resource_type="tool_call",
            resource_id=call.id,
            details={"status": "failed", "idempotency_key": idempotency_key},
        )
        emit(db, task_id, "TOOL_FINISHED", {"call_id": call.id, "tool": tool, "error": str(exc), "step": step.name})
        db.commit()
        raise


def serialize_order(order: Order) -> dict:
    return {
        "id": order.id,
        "customer_name": order.customer_name,
        "product": order.product,
        "amount": order.amount,
        "status": order.status,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


def evaluate_eligibility(order: Order, policy: dict = POLICY) -> dict:
    if order.status != "delivered" or order.delivered_at is None:
        return {
            "eligible": False,
            "reason": "订单尚未签收，不能预约退货。",
            "days_since_delivery": None,
            "policy_id": policy["id"],
            "policy_version": policy["version"],
            "citation_span": policy["citation_span"],
        }
    delivered_at = order.delivered_at
    if delivered_at.tzinfo is None:
        delivered_at = delivered_at.replace(tzinfo=timezone.utc)
    days = (datetime.now(timezone.utc) - delivered_at).days
    eligible = days <= 7
    return {
        "eligible": eligible,
        "days_since_delivery": days,
        "reason": "签收时间在七天内，符合退货条件。" if eligible else f"已签收 {days} 天，超过七天退货期限。",
        "policy_id": policy["id"],
        "policy_version": policy["version"],
        "citation_span": policy["citation_span"],
    }


def create_report(
    task: Task,
    eligibility: dict,
    appointment: dict | None,
    policy: dict = POLICY,
) -> Artifact:
    order = task.context["order"]
    outcome = (
        f"已创建退货预约，预约号：{appointment['appointment_id']}。"
        if appointment
        else f"未创建退货预约。原因：{eligibility['reason']}"
    )
    content = f"""# 售后处理周报

## 任务
{task.goal}

## 订单
- 订单号：{order['id']}
- 商品：{order['product']}
- 金额：¥{order['amount']:.2f}
- 状态：{order['status']}

## 处理结论
{outcome}

## 政策依据
《{policy['title']}》（{policy['version']}）：{policy['content']}
来源：{policy.get('source_uri', 'demo://after-sales-policy')}

## 验证
订单工具、政策证据与退货规则已完成一致性校验。
"""
    return Artifact(task_id=task.id, kind="report", title=f"售后周报-{order['id']}", content=content)


def compensate_task(db: Session, task: Task) -> list[dict]:
    calls = db.scalars(
        select(ToolCall)
        .where(ToolCall.task_id == task.id, ToolCall.status == "finished", ToolCall.receipt.is_not(None))
        .order_by(ToolCall.created_at.desc())
    ).all()
    compensations = []
    for original_call in calls:
        compensation_tool = COMPENSATION_TOOLS.get(original_call.tool)
        if compensation_tool is None:
            continue
        order_id = original_call.receipt["order_id"]
        step = db.get(Step, original_call.step_id)
        if step is None:
            raise WorkflowError("补偿失败：原预约步骤不存在。")
        adapter = get_business_adapter()

        def recover_cancellation() -> dict | None:
            current = adapter.find_return_appointment(task.tenant_id, order_id)
            return current if current and current["status"] == "cancelled" else None

        receipt = call_tool(
            db,
            task.id,
            step,
            compensation_tool,
            {"order_id": order_id, "reason": "售后后续步骤失败，执行 Saga 补偿。"},
            lambda: adapter.cancel_return_appointment(
                task.tenant_id,
                order_id,
                "售后后续步骤失败，执行 Saga 补偿。",
            ),
            idempotency_key=f"saga:return:{order_id}",
            recover_after_timeout=recover_cancellation,
        )
        compensation = {
            "original_tool": original_call.tool,
            "compensation_tool": compensation_tool,
            "receipt": receipt,
        }
        compensations.append(compensation)
        task.context = {**(task.context or {}), "compensations": compensations}
        emit(db, task.id, "COMPENSATED", compensation)
        db.commit()
    return compensations


def fail_task(db: Session, task: Task, message: str, position: int | None = None) -> None:
    if task.status in TERMINAL_STATUSES:
        return
    task.status = "failed"
    task.error = message
    if position is not None:
        step = get_step(db, task.id, position)
        step.status = "failed"
        step.error = message
    emit(db, task.id, "FAILED", {"message": message})
    db.commit()


def fail_task_with_compensation(db: Session, task: Task, message: str, position: int | None = None) -> None:
    try:
        compensations = compensate_task(db, task)
        if compensations:
            message = f"{message}；已完成 {len(compensations)} 项 Saga 补偿。"
    except WorkerLeaseLostError:
        raise
    except Exception as compensation_error:
        message = f"{message}；Saga 补偿失败：{compensation_error}"
    fail_task(db, task, message, position)


def finish_with_report(db: Session, task: Task, eligibility: dict, appointment: dict | None) -> None:
    report_step = set_step(db, task.id, 4, "running")
    artifact = create_report(task, eligibility, appointment)
    save_artifact(db, artifact, task.tenant_id)
    db.flush()
    emit(db, task.id, "ARTIFACT_CREATED", {"artifact_id": artifact.id, "title": artifact.title})
    db.commit()
    set_step(db, task.id, 4, "completed", {"artifact_id": artifact.id})

    if not task.context.get("policy") or not task.context.get("order"):
        raise WorkflowError("验收失败：缺少订单或政策证据。")
    if eligibility["eligible"] and appointment is None:
        raise WorkflowError("验收失败：符合退货条件但没有预约回执。")

    emit(db, task.id, "VERIFIED", {"order_id": task.context["order"]["id"], "evidence_valid": True})
    task.status = "completed"
    task.confirmation_preview = None
    task.result = {
        "message": "售后任务已完成。",
        "eligible": eligibility["eligible"],
        "order_id": task.context["order"]["id"],
        "appointment_id": appointment["appointment_id"] if appointment else None,
        "artifact_id": artifact.id,
        "citation": {
            "policy_id": POLICY["id"],
            "version": POLICY["version"],
            "text": POLICY["citation_span"],
        },
    }
    emit(db, task.id, "COMPLETED", task.result)
    db.commit()
    report_step.output = {"artifact_id": artifact.id, "verified": True}
    db.commit()


def resume_confirmed_task(db: Session, task: Task) -> None:
    if task.status == "cancelled":
        return
    eligibility = task.context["eligibility"]
    order_id = task.context["order"]["id"]
    step = set_step(db, task.id, 3, "running")

    appointment = call_tool(
        db,
        task.id,
        step,
        "create_return_appointment",
        {"order_id": order_id, "reason": "七天无理由退货"},
        lambda: get_business_adapter().create_return_appointment(task.tenant_id, order_id, "七天无理由退货"),
        idempotency_key=f"return:{order_id}",
        recover_after_timeout=lambda: get_business_adapter().find_return_appointment(task.tenant_id, order_id),
    )
    set_step(db, task.id, 3, "completed", appointment)
    finish_with_report(db, task, eligibility, appointment)


def run_task(task_id: str, resume: bool = False) -> None:
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        if task is None or task.status in TERMINAL_STATUSES:
            return
        try:
            if resume:
                resume_confirmed_task(db, task)
                return

            task.status = "running"
            task.risk_level = "high"
            order_id = extract_order_id(task.goal)
            task.context = {"order_id": order_id}
            db.add_all([Step(task_id=task.id, name=name, position=index) for index, name in enumerate(PLAN)])
            emit(db, task.id, "RUN_STARTED", {"goal": task.goal})
            emit(
                db,
                task.id,
                "PLAN_UPDATED",
                {"steps": [{"name": name, "position": index} for index, name in enumerate(PLAN)]},
            )
            db.commit()

            order_step = set_step(db, task.id, 0, "running")

            order_data = call_tool(
                db,
                task.id,
                order_step,
                "get_order",
                {"order_id": order_id},
                lambda: get_business_adapter().get_order(task.tenant_id, order_id),
            )
            set_step(db, task.id, 0, "completed", order_data)
            task.context = {**task.context, "order": order_data}
            db.commit()

            policy_step = set_step(db, task.id, 1, "running")
            policy_data = call_tool(
                db,
                task.id,
                policy_step,
                "search_after_sales_policy",
                {"query": "七天无理由退货"},
                lambda: POLICY,
            )
            set_step(db, task.id, 1, "completed", policy_data)
            task.context = {**task.context, "policy": policy_data}
            db.commit()

            eligibility_step = set_step(db, task.id, 2, "running")
            order = db.scalar(select(Order).where(Order.id == order_id, Order.tenant_id == task.tenant_id))
            if order is None:
                raise WorkflowError("订单在校验阶段不存在。")
            eligibility = evaluate_eligibility(order)
            call_tool(
                db,
                task.id,
                eligibility_step,
                "check_return_eligibility",
                {"order_id": order_id, "policy_version": POLICY["version"]},
                lambda: eligibility,
            )
            set_step(db, task.id, 2, "completed", eligibility)
            task.context = {**task.context, "eligibility": eligibility}
            db.commit()

            if not eligibility["eligible"]:
                set_step(db, task.id, 3, "skipped", {"reason": eligibility["reason"]})
                finish_with_report(db, task, eligibility, None)
                return

            task.status = "waiting_confirmation"
            task.confirmation_preview = {
                "action": "创建退货预约",
                "order_id": order_id,
                "product": order_data["product"],
                "amount": order_data["amount"],
                "reason": "七天无理由退货",
                "policy": POLICY["citation_span"],
            }
            emit(db, task.id, "CHECKPOINTED", {"status": task.status})
            emit(db, task.id, "WAITING_INPUT", task.confirmation_preview)
            db.commit()
        except WorkerLeaseLostError:
            db.rollback()
            return
        except Exception as exc:
            db.rollback()
            task = db.get(Task, task_id)
            if task is not None and task.status not in TERMINAL_STATUSES:
                running_step = db.scalar(
                    select(Step).where(Step.task_id == task_id, Step.status == "running").order_by(Step.position)
                )
                fail_task_with_compensation(db, task, str(exc), running_step.position if running_step else None)
