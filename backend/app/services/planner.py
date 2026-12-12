import re

from pydantic import ValidationError

from app.config import settings
from app.contracts import PlanProposal, PlanSpec, StepSpec
from app.services.models import ModelAdapter, ModelAdapterError, get_model_adapter


EXPECTED_PLAN = [
    ("query_order", "order_agent", "get_order", [], None),
    ("search_policy", "knowledge_agent", "search_after_sales_policy", [], None),
    ("check_eligibility", "customer_service_agent", "check_return_eligibility", ["query_order", "search_policy"], None),
    ("create_appointment", "office_agent", "create_return_appointment", ["check_eligibility"], "cancel_return_appointment"),
    ("generate_report", "office_agent", "generate_after_sales_report", ["create_appointment"], None),
]


class PlanningError(Exception):
    pass


def route_goal(goal: str) -> str:
    has_order = re.search(r"(?<![A-Z0-9])SO-\d{4}(?!\d)", goal.upper()) is not None
    needs_after_sales = any(keyword in goal for keyword in ("退货", "售后", "周报"))
    if has_order and needs_after_sales:
        return "after_sales"
    if has_order:
        return "order_status"
    if any(keyword in goal for keyword in ("政策", "退货", "售后", "怎么", "如何")):
        return "faq"
    return "unsupported"


def _schema(properties: dict[str, str], required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": {name: {"type": value} for name, value in properties.items()},
        "required": required or list(properties),
        "additionalProperties": False,
    }


def default_after_sales_plan() -> PlanSpec:
    specs = [
        StepSpec(
            step_id="query_order",
            name="查询订单",
            owner="order_agent",
            tool="get_order",
            depends_on=[],
            input_schema=_schema({"order_id": "string"}),
            output_schema=_schema({"id": "string", "status": "string", "product": "string"}),
            budget=1,
            acceptance=["订单必须来自订单工具。", "订单号必须与用户请求一致。"],
        ),
        StepSpec(
            step_id="search_policy",
            name="检索售后政策",
            owner="knowledge_agent",
            tool="search_after_sales_policy",
            depends_on=[],
            input_schema=_schema({"query": "string"}),
            output_schema=_schema({"id": "string", "version": "string", "citation_span": "string"}),
            budget=1,
            acceptance=["必须返回政策版本和引用片段。"],
        ),
        StepSpec(
            step_id="check_eligibility",
            name="校验退货条件",
            owner="customer_service_agent",
            tool="check_return_eligibility",
            depends_on=["query_order", "search_policy"],
            input_schema=_schema({"order_id": "string", "policy_version": "string"}),
            output_schema=_schema({"eligible": "boolean", "reason": "string"}),
            budget=1,
            acceptance=["资格必须由服务端规则计算。", "结论必须关联订单和政策版本。"],
        ),
        StepSpec(
            step_id="create_appointment",
            name="创建退货预约",
            owner="office_agent",
            tool="create_return_appointment",
            depends_on=["check_eligibility"],
            input_schema=_schema({"order_id": "string", "reason": "string"}),
            output_schema=_schema({"appointment_id": "string", "order_id": "string", "status": "string"}),
            budget=3,
            compensation="cancel_return_appointment",
            acceptance=["只有符合条件且人工确认后才能执行。", "同一订单最多创建一个预约。"],
        ),
        StepSpec(
            step_id="generate_report",
            name="生成售后周报",
            owner="office_agent",
            tool="generate_after_sales_report",
            depends_on=["create_appointment"],
            input_schema=_schema({"order_id": "string"}),
            output_schema=_schema({"artifact_id": "string"}),
            budget=1,
            acceptance=["报告必须包含订单事实、处理结论和政策依据。", "独立验收通过后才能交付。"],
        ),
    ]
    return PlanSpec(route="after_sales", total_budget=7, max_steps=5, steps=specs)


def default_order_status_plan() -> PlanSpec:
    query = default_after_sales_plan().steps[0].model_copy(deep=True)
    return PlanSpec(route="order_status", total_budget=1, max_steps=1, steps=[query])


def default_faq_plan() -> PlanSpec:
    retrieval = StepSpec(
        step_id="search_knowledge",
        name="检索企业知识",
        owner="knowledge_agent",
        tool="search_knowledge",
        depends_on=[],
        input_schema=_schema({"query": "string"}),
        output_schema=_schema({"evidence": "array"}),
        budget=1,
        acceptance=["检索前执行租户、ACL 和有效期过滤。", "回答必须附引用；无证据时明确拒答。"],
    )
    return PlanSpec(route="faq", total_budget=1, max_steps=1, steps=[retrieval])


def validate_after_sales_plan(plan: PlanSpec) -> PlanSpec:
    if plan.route != "after_sales" or plan.max_steps != len(EXPECTED_PLAN):
        raise PlanningError("计划路由或步数不符合售后任务约束。")
    if len(plan.steps) != len(EXPECTED_PLAN):
        raise PlanningError("售后计划必须包含完整的五个步骤。")
    if sum(step.budget for step in plan.steps) > plan.total_budget:
        raise PlanningError("计划预算不足，已停止执行。")

    for step, (step_id, owner, tool, dependencies, compensation) in zip(plan.steps, EXPECTED_PLAN, strict=True):
        if step.step_id != step_id or step.owner != owner or step.tool != tool:
            raise PlanningError(f"计划步骤 {step_id} 的角色或工具不在白名单内。")
        if step.depends_on != dependencies:
            raise PlanningError(f"计划步骤 {step_id} 的依赖关系不符合安全执行顺序。")
        if step.compensation != compensation:
            raise PlanningError(f"计划步骤 {step_id} 的补偿动作不符合服务端安全约束。")
        if step.retry_policy != "never" and tool == "create_return_appointment":
            raise PlanningError("退货预约不允许自动重试。")
    return plan


def create_after_sales_plan(
    goal: str,
    adapter: ModelAdapter | None = None,
    skill_plan: PlanSpec | None = None,
) -> PlanSpec:
    if route_goal(goal) != "after_sales":
        raise PlanningError("完整售后规划器只接受包含订单号及退货、售后或周报目标的任务。")
    canonical = skill_plan or default_after_sales_plan()
    if settings.model_provider == "openai":
        adapter = adapter or get_model_adapter(settings)
        if adapter is None:
            raise ModelAdapterError("模型模式未正确配置。")
        try:
            proposal = adapter.generate_structured(
                PlanProposal,
                "你是企业售后 Planner。只生成执行计划，不调用工具，不改变角色、工具白名单、依赖和验收约束。",
                f"为以下目标生成 PlanProposal。可用计划结构以五个售后步骤为限：{goal}",
            )
            steps = [
                StepSpec(
                    **step.model_dump(exclude={"input_schema", "output_schema"}),
                    input_schema=canonical_step.input_schema,
                    output_schema=canonical_step.output_schema,
                )
                for step, canonical_step in zip(proposal.steps, canonical.steps, strict=False)
            ]
            plan = PlanSpec(
                schema_version=proposal.schema_version,
                route=proposal.route,
                total_budget=proposal.total_budget,
                max_steps=proposal.max_steps,
                loop_window=proposal.loop_window,
                loop_threshold=proposal.loop_threshold,
                steps=steps,
            )
        except (ValidationError, ValueError) as exc:
            raise PlanningError("模型输出的计划未通过 Schema 校验。") from exc
    else:
        plan = canonical.model_copy(deep=True)
    return validate_after_sales_plan(plan)
