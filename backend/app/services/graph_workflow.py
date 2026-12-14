import logging
import operator
import sqlite3
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import select

from app.config import settings
from app.contracts import PlanSpec
from app.db import SessionLocal
from app.models import Artifact, Step, Task, User
from app.services.artifacts import ArtifactStorageError, delete_artifact_object, read_artifact, save_artifact
from app.services.business import get_business_adapter
from app.services.cancellation import TaskCancelledError
from app.services.events import emit
from app.services.harness import AgentCall, args_hash, runAgent
from app.services.knowledge import retrieve_knowledge, search_current_policy
from app.services.planner import (
    create_after_sales_plan,
    default_faq_plan,
    default_order_status_plan,
    route_goal,
)
from app.services.skills import AFTER_SALES_SKILL_KEY, require_active_skill
from app.services.telemetry import trace_node
from app.services.workflow import (
    TERMINAL_STATUSES,
    WorkflowError,
    call_tool,
    create_report,
    ensure_task_active,
    extract_order_id,
    fail_task_with_compensation,
    get_step,
    set_step,
)
from app.services.worker import WorkerLeaseLostError


logger = logging.getLogger(__name__)


class TaskState(TypedDict, total=False):
    task_id: str
    trace_id: str
    tenant_id: str
    user_id: str
    goal: str
    route: str
    plan: dict
    calls: Annotated[list[AgentCall], operator.add]
    remaining_budget: int
    order: dict
    policy: dict
    eligibility: dict
    approved: bool
    appointment: dict | None
    artifact_id: str
    evidence: list[dict]
    answer: str
    verification: dict


def _checkpoint_path(url: str) -> str:
    if url in {"sqlite://", "sqlite:///:memory:"}:
        return ":memory:"
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        raise ValueError("LangGraph Checkpointer 当前仅支持 SQLite 连接。")
    path = Path(url.removeprefix(prefix))
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


_checkpoint_connection = sqlite3.connect(_checkpoint_path(settings.checkpoint_database_url), check_same_thread=False)
checkpointer = SqliteSaver(_checkpoint_connection)
checkpointer.setup()


def _plan(state: TaskState) -> PlanSpec:
    return PlanSpec.model_validate(state["plan"])


def _authorize_call(state: TaskState, tool: str, args: dict, parallel: bool = False) -> dict:
    plan = _plan(state)
    step = next(item for item in plan.steps if item.tool == tool)
    call = AgentCall(tool=tool, argsHash=args_hash(args), cost=step.budget)
    calls = [*state.get("calls", []), call]
    result = runAgent(calls, plan.total_budget, plan.loop_window, plan.loop_threshold)
    if result["status"] == "budget_exceeded":
        raise WorkflowError(f"工具 {tool} 超出任务预算，已停止执行。")
    if result["status"] == "loop_detected":
        raise WorkflowError(f"工具 {tool} 触发重复调用保护，已停止执行。")
    guard = {"calls": [call]}
    if not parallel:
        guard["remaining_budget"] = result["remaining"]
    return guard


def route_node(state: TaskState) -> dict:
    order_id = extract_order_id(state["goal"])
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        if task is None or task.status in TERMINAL_STATUSES:
            raise WorkflowError("任务不存在或已结束。")
        user = db.get(User, task.user_id)
        require_active_skill(db, AFTER_SALES_SKILL_KEY, user.roles if user else [])
        task.status = "running"
        task.risk_level = "high"
        task.context = {"order_id": order_id}
        emit(db, task.id, "RUN_STARTED", {"goal": task.goal, "orchestrator": "langgraph"})
        db.commit()
    return {"route": "after_sales", "tenant_id": task.tenant_id, "user_id": task.user_id}


def plan_node(state: TaskState) -> dict:
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        user = db.get(User, task.user_id)
        skill = require_active_skill(db, AFTER_SALES_SKILL_KEY, user.roles if user else [])
        skill_plan = PlanSpec.model_validate(skill.manifest["plan"])
        plan = create_after_sales_plan(state["goal"], skill_plan=skill_plan)
        plan_data = plan.model_dump(mode="json")
        skill_data = {"key": skill.skill_key, "version": skill.version, "checksum": skill.checksum}
        existing = db.scalar(select(Step.id).where(Step.task_id == task.id).limit(1))
        if not existing:
            db.add_all(
                [Step(task_id=task.id, name=step.name, position=index) for index, step in enumerate(plan.steps)]
            )
        task.context = {**task.context, "plan": plan_data, "skill": skill_data}
        emit(db, task.id, "PLAN_UPDATED", {"plan": plan_data, "skill": skill_data})
        db.commit()
    return {"plan": plan_data, "calls": [], "remaining_budget": plan.total_budget}


def query_order_node(state: TaskState) -> dict:
    order_id = extract_order_id(state["goal"])
    args = {"order_id": order_id}
    guard = _authorize_call(state, "get_order", args, parallel=True)
    with SessionLocal() as db:
        step = set_step(db, state["task_id"], 0, "running")

        order = call_tool(
            db,
            state["task_id"],
            step,
            "get_order",
            args,
            lambda: get_business_adapter().get_order(state["tenant_id"], order_id),
        )
        set_step(db, state["task_id"], 0, "completed", order)
    return {**guard, "order": order}


def search_policy_node(state: TaskState) -> dict:
    args = {"query": "七天无理由退货"}
    guard = _authorize_call(state, "search_after_sales_policy", args, parallel=True)
    with SessionLocal() as db:
        step = set_step(db, state["task_id"], 1, "running")
        user = db.get(User, state["user_id"])
        if user is None or not user.is_active:
            raise WorkflowError("任务用户已失效，停止知识检索。")

        def search_policy() -> dict:
            with SessionLocal() as tool_db:
                policy = search_current_policy(
                    tool_db,
                    args["query"],
                    tenant_id=state["tenant_id"],
                    roles=user.roles,
                )
            if policy is None:
                raise WorkflowError("未找到当前有效且有权限访问的退货政策，已停止售后执行。")
            return policy

        policy = call_tool(
            db,
            state["task_id"],
            step,
            "search_after_sales_policy",
            args,
            search_policy,
        )
        set_step(db, state["task_id"], 1, "completed", policy)
    return {**guard, "policy": policy}


def eligibility_node(state: TaskState) -> dict:
    order_id = state["order"]["id"]
    args = {"order_id": order_id, "policy_version": state["policy"]["version"]}
    guard = _authorize_call(state, "check_return_eligibility", args)
    with SessionLocal() as db:
        step = set_step(db, state["task_id"], 2, "running")
        eligibility = call_tool(
            db,
            state["task_id"],
            step,
            "check_return_eligibility",
            args,
            lambda: get_business_adapter().evaluate_return_eligibility(
                state["tenant_id"], order_id, state["policy"]
            ),
        )
        set_step(db, state["task_id"], 2, "completed", eligibility)
        task = db.get(Task, state["task_id"])
        task.context = {
            **task.context,
            "order": state["order"],
            "policy": state["policy"],
            "eligibility": eligibility,
        }
        db.commit()
    return {**guard, "eligibility": eligibility}


def approval_node(state: TaskState) -> dict:
    if not state["eligibility"]["eligible"]:
        with SessionLocal() as db:
            set_step(db, state["task_id"], 3, "skipped", {"reason": state["eligibility"]["reason"]})
        return {"approved": False, "appointment": None}

    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        preview = task.confirmation_preview or {
            "action": "创建退货预约",
            "order_id": state["order"]["id"],
            "product": state["order"]["product"],
            "amount": state["order"]["amount"],
            "reason": "七天无理由退货",
            "policy": state["policy"]["citation_span"],
        }
        if not task.confirmation_key:
            task.status = "waiting_confirmation"
            task.confirmation_preview = preview
            emit(db, task.id, "CHECKPOINTED", {"status": task.status})
            emit(db, task.id, "WAITING_INPUT", preview)
            db.commit()

    decision = interrupt(preview)
    if not decision.get("confirmed"):
        with SessionLocal() as db:
            task = db.get(Task, state["task_id"])
            task.status = "cancelled"
            task.confirmation_preview = None
            set_step(db, task.id, 3, "skipped", {"reason": "用户取消了退货预约。"})
            emit(db, task.id, "CANCELLED", {"reason": "用户拒绝了高风险操作。"})
            db.commit()
        return {"approved": False, "appointment": None}
    return {"approved": True}


def appointment_node(state: TaskState) -> dict:
    if not state.get("approved"):
        return {"appointment": None}
    order_id = state["order"]["id"]
    args = {"order_id": order_id, "reason": "七天无理由退货"}
    guard = _authorize_call(state, "create_return_appointment", args)
    with SessionLocal() as db:
        step = set_step(db, state["task_id"], 3, "running")

        appointment = call_tool(
            db,
            state["task_id"],
            step,
            "create_return_appointment",
            args,
            lambda: get_business_adapter().create_return_appointment(
                state["tenant_id"], order_id, args["reason"]
            ),
            idempotency_key=f"return:{order_id}",
            recover_after_timeout=lambda: get_business_adapter().find_return_appointment(
                state["tenant_id"], order_id
            ),
        )
        set_step(db, state["task_id"], 3, "completed", appointment)
    return {**guard, "appointment": appointment}


def report_node(state: TaskState) -> dict:
    args = {"order_id": state["order"]["id"]}
    guard = _authorize_call(state, "generate_after_sales_report", args)
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        step = set_step(db, task.id, 4, "running")

        def generate_report() -> dict:
            with SessionLocal() as tool_db:
                tool_task = tool_db.get(Task, task.id)
                existing = tool_db.scalar(select(Artifact).where(Artifact.task_id == task.id))
                if existing:
                    return {"artifact_id": existing.id, "title": existing.title, "duplicate_prevented": True}
                artifact = create_report(tool_task, state["eligibility"], state.get("appointment"), state["policy"])
                try:
                    ensure_task_active(tool_db, tool_task)
                    save_artifact(tool_db, artifact, state["tenant_id"])
                    ensure_task_active(tool_db, tool_task)
                    tool_db.commit()
                except Exception:
                    tool_db.rollback()
                    if artifact.storage_key:
                        with SessionLocal() as check_db:
                            persisted = check_db.get(Artifact, artifact.id)
                        if persisted is None:
                            try:
                                delete_artifact_object(artifact)
                            except ArtifactStorageError:
                                logger.exception("Failed to clean up an uncommitted artifact object: %s", artifact.id)
                    raise
                tool_db.refresh(artifact)
                return {"artifact_id": artifact.id, "title": artifact.title, "duplicate_prevented": False}

        def recover_report() -> dict | None:
            with SessionLocal() as tool_db:
                existing = tool_db.scalar(select(Artifact).where(Artifact.task_id == task.id))
                if existing is None:
                    return None
                return {"artifact_id": existing.id, "title": existing.title, "duplicate_prevented": True}

        receipt = call_tool(
            db,
            task.id,
            step,
            "generate_after_sales_report",
            args,
            generate_report,
            idempotency_key=f"report:{task.id}",
            recover_after_timeout=recover_report,
        )
        if not receipt["duplicate_prevented"]:
            emit(db, task.id, "ARTIFACT_CREATED", {"artifact_id": receipt["artifact_id"], "title": receipt["title"]})
        set_step(db, task.id, 4, "completed", receipt)
    return {**guard, "artifact_id": receipt["artifact_id"]}


def verifier_node(state: TaskState) -> dict:
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        ensure_task_active(db, task)
        artifact = db.get(Artifact, state["artifact_id"])
        if not state.get("order") or not state.get("policy") or artifact is None:
            raise WorkflowError("验收失败：缺少订单、政策证据或报告产物。")
        if state["eligibility"]["policy_version"] != state["policy"]["version"]:
            raise WorkflowError("验收失败：资格判断与政策版本不一致。")
        if state["eligibility"]["eligible"]:
            receipt = state.get("appointment") or {}
            appointment = (
                get_business_adapter().find_return_appointment(state["tenant_id"], state["order"]["id"])
                if receipt.get("appointment_id")
                else None
            )
            if (
                appointment is None
                or appointment["appointment_id"] != receipt["appointment_id"]
                or appointment["order_id"] != state["order"]["id"]
                or appointment["status"] != "scheduled"
            ):
                raise WorkflowError("验收失败：符合退货条件但没有有效预约回执。")
        elif get_step(db, task.id, 3).status != "skipped":
            raise WorkflowError("验收失败：不可退货订单未跳过预约步骤。")
        if state["policy"]["citation_span"] not in read_artifact(artifact):
            raise WorkflowError("验收失败：报告缺少政策引用。")

        verification = {
            "order_id": state["order"]["id"],
            "evidence_valid": True,
            "artifact_valid": True,
            "appointment_valid": True,
        }
        emit(db, task.id, "VERIFIED", verification)
        task.status = "completed"
        task.confirmation_preview = None
        task.result = {
            "message": "售后任务已完成。",
            "eligible": state["eligibility"]["eligible"],
            "order_id": state["order"]["id"],
            "appointment_id": (state.get("appointment") or {}).get("appointment_id"),
            "artifact_id": artifact.id,
            "citation": {
                "policy_id": state["policy"]["id"],
                "version": state["policy"]["version"],
                "text": state["policy"]["citation_span"],
            },
        }
        report_step = get_step(db, task.id, 4)
        report_step.output = {**report_step.output, "verified": True}
        emit(db, task.id, "COMPLETED", task.result)
        db.commit()
    return {"verification": verification}


def faq_route_node(state: TaskState) -> dict:
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        if task is None or task.status in TERMINAL_STATUSES:
            raise WorkflowError("任务不存在或已结束。")
        task.status = "running"
        task.risk_level = "read_only"
        task.context = {}
        emit(db, task.id, "RUN_STARTED", {"goal": task.goal, "orchestrator": "langgraph", "route": "faq"})
        db.commit()
    return {"route": "faq", "tenant_id": task.tenant_id, "user_id": task.user_id}


def faq_plan_node(state: TaskState) -> dict:
    plan = default_faq_plan()
    plan_data = plan.model_dump(mode="json")
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        if not db.scalar(select(Step.id).where(Step.task_id == task.id).limit(1)):
            db.add(Step(task_id=task.id, name=plan.steps[0].name, position=0))
        task.context = {**task.context, "plan": plan_data}
        emit(db, task.id, "PLAN_UPDATED", {"plan": plan_data})
        db.commit()
    return {"plan": plan_data, "calls": [], "remaining_budget": plan.total_budget}


def faq_retrieve_node(state: TaskState) -> dict:
    args = {"query": state["goal"]}
    guard = _authorize_call(state, "search_knowledge", args)
    with SessionLocal() as db:
        step = set_step(db, state["task_id"], 0, "running")
        user = db.get(User, state["user_id"])
        if user is None or not user.is_active:
            raise WorkflowError("任务用户已失效，停止知识检索。")
        def search_knowledge() -> dict:
            with SessionLocal() as tool_db:
                return {
                    "evidence": retrieve_knowledge(
                        tool_db,
                        state["goal"],
                        tenant_id=state["tenant_id"],
                        roles=user.roles,
                        limit=3,
                    )
                }

        receipt = call_tool(
            db,
            state["task_id"],
            step,
            "search_knowledge",
            args,
            search_knowledge,
        )
        set_step(db, state["task_id"], 0, "completed", receipt)
    return {**guard, "evidence": receipt["evidence"]}


def faq_verifier_node(state: TaskState) -> dict:
    evidence = state.get("evidence", [])
    if evidence:
        primary = evidence[0]
        if primary["citation_span"] not in primary["content"]:
            raise WorkflowError("验收失败：FAQ 引用片段不属于来源文档。")
        answer = primary["citation_span"]
        message = "已根据当前有效的企业资料生成回答。"
        policy = {
            "id": primary["document_key"],
            "version": primary["version"],
            "title": primary["title"],
            "content": primary["content"],
            "citation_span": primary["citation_span"],
            "source_uri": primary["source_uri"],
            "source_hash": primary["source_hash"],
        }
    else:
        answer = "未找到当前有效且有权访问的相关资料，请补充资料或转人工处理。"
        message = "没有足够证据，未生成事实性回答。"
        policy = None
        primary = None

    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        ensure_task_active(db, task)
        task.context = {
            **task.context,
            "evidence": evidence,
            **({"policy": policy} if policy else {}),
        }
        verification = {"evidence_valid": bool(evidence), "answer_withheld": not evidence}
        task.status = "completed"
        task.result = {
            "message": message,
            "kind": "faq",
            "answer": answer,
            "citations": [primary] if primary else [],
            "order_id": None,
            "appointment_id": None,
            "artifact_id": None,
        }
        emit(db, task.id, "VERIFIED", verification)
        emit(db, task.id, "COMPLETED", task.result)
        db.commit()
    return {"answer": answer, "verification": verification}


def add_traced_node(graph, name: str, node) -> None:
    graph.add_node(name, trace_node(node, name))


def build_faq_graph(saver=checkpointer):
    graph = StateGraph(TaskState)
    add_traced_node(graph, "router", faq_route_node)
    add_traced_node(graph, "planner", faq_plan_node)
    add_traced_node(graph, "search_knowledge", faq_retrieve_node)
    add_traced_node(graph, "verifier", faq_verifier_node)
    graph.add_edge(START, "router")
    graph.add_edge("router", "planner")
    graph.add_edge("planner", "search_knowledge")
    graph.add_edge("search_knowledge", "verifier")
    graph.add_edge("verifier", END)
    return graph.compile(checkpointer=saver)


def order_status_route_node(state: TaskState) -> dict:
    order_id = extract_order_id(state["goal"])
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        if task is None or task.status in TERMINAL_STATUSES:
            raise WorkflowError("任务不存在或已结束。")
        task.status = "running"
        task.risk_level = "read_only"
        task.context = {"order_id": order_id}
        emit(db, task.id, "RUN_STARTED", {"goal": task.goal, "orchestrator": "langgraph", "route": "order_status"})
        db.commit()
    return {"route": "order_status", "tenant_id": task.tenant_id, "user_id": task.user_id}


def order_status_plan_node(state: TaskState) -> dict:
    plan = default_order_status_plan()
    plan_data = plan.model_dump(mode="json")
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        if not db.scalar(select(Step.id).where(Step.task_id == task.id).limit(1)):
            db.add(Step(task_id=task.id, name=plan.steps[0].name, position=0))
        task.context = {**task.context, "plan": plan_data}
        emit(db, task.id, "PLAN_UPDATED", {"plan": plan_data})
        db.commit()
    return {"plan": plan_data, "calls": [], "remaining_budget": plan.total_budget}


def order_status_verifier_node(state: TaskState) -> dict:
    expected_order_id = extract_order_id(state["goal"])
    if state["order"]["id"] != expected_order_id:
        raise WorkflowError("验收失败：订单工具返回了其他订单。")
    with SessionLocal() as db:
        task = db.get(Task, state["task_id"])
        ensure_task_active(db, task)
        task.context = {**task.context, "order": state["order"]}
        verification = {"order_id": expected_order_id, "order_valid": True}
        task.status = "completed"
        task.result = {
            "message": "订单查询已完成。",
            "kind": "order_status",
            "order_id": expected_order_id,
            "appointment_id": None,
            "artifact_id": None,
        }
        emit(db, task.id, "VERIFIED", verification)
        emit(db, task.id, "COMPLETED", task.result)
        db.commit()
    return {"verification": verification}


def build_order_status_graph(saver=checkpointer):
    graph = StateGraph(TaskState)
    add_traced_node(graph, "router", order_status_route_node)
    add_traced_node(graph, "planner", order_status_plan_node)
    add_traced_node(graph, "query_order", query_order_node)
    add_traced_node(graph, "verifier", order_status_verifier_node)
    graph.add_edge(START, "router")
    graph.add_edge("router", "planner")
    graph.add_edge("planner", "query_order")
    graph.add_edge("query_order", "verifier")
    graph.add_edge("verifier", END)
    return graph.compile(checkpointer=saver)


def build_after_sales_graph(saver=checkpointer):
    graph = StateGraph(TaskState)
    add_traced_node(graph, "router", route_node)
    add_traced_node(graph, "planner", plan_node)
    add_traced_node(graph, "query_order", query_order_node)
    add_traced_node(graph, "search_policy", search_policy_node)
    add_traced_node(graph, "check_eligibility", eligibility_node)
    add_traced_node(graph, "approval", approval_node)
    add_traced_node(graph, "create_appointment", appointment_node)
    add_traced_node(graph, "generate_report", report_node)
    add_traced_node(graph, "verifier", verifier_node)
    graph.add_edge(START, "router")
    graph.add_edge("router", "planner")
    graph.add_edge("planner", "query_order")
    graph.add_edge("planner", "search_policy")
    graph.add_edge("query_order", "check_eligibility")
    graph.add_edge("search_policy", "check_eligibility")
    graph.add_edge("check_eligibility", "approval")
    graph.add_edge("approval", "create_appointment")
    graph.add_edge("create_appointment", "generate_report")
    graph.add_edge("generate_report", "verifier")
    graph.add_edge("verifier", END)
    return graph.compile(checkpointer=saver)


after_sales_graph = build_after_sales_graph()
order_status_graph = build_order_status_graph()
faq_graph = build_faq_graph()


def run_graph_task(task_id: str, resume: bool = False) -> None:
    config = {"configurable": {"thread_id": task_id}}
    try:
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            if task is None or task.status in TERMINAL_STATUSES:
                return
            goal = task.goal
            trace_id = task.trace_id

        route = route_goal(goal)
        if route == "after_sales":
            graph = after_sales_graph
        elif route == "order_status":
            graph = order_status_graph
        elif route == "faq":
            graph = faq_graph
        else:
            raise WorkflowError("当前支持单订单查询、企业知识 FAQ 和完整售后任务，请明确任务目标。")

        snapshot = graph.get_state(config)
        if resume:
            graph.invoke(Command(resume={"confirmed": True}), config=config)
        elif snapshot.next:
            graph.invoke(None, config=config)
        else:
            graph.invoke({"task_id": task_id, "trace_id": trace_id, "goal": goal}, config=config)
    except (WorkerLeaseLostError, TaskCancelledError):
        return
    except Exception as exc:
        with SessionLocal() as db:
            db.rollback()
            task = db.get(Task, task_id)
            if task is None or task.status in TERMINAL_STATUSES or task.status == "waiting_confirmation":
                return
            running_step = db.scalar(
                select(Step).where(Step.task_id == task_id, Step.status == "running").order_by(Step.position)
            )
            fail_task_with_compensation(db, task, str(exc), running_step.position if running_step else None)
