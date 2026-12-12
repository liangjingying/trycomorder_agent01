from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ToolContractError(Exception):
    pass


class ToolAuthorizationError(Exception):
    pass


class ToolTimeoutError(Exception):
    pass


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class GetOrderInput(StrictModel):
    order_id: str = Field(pattern=r"^SO-\d{4}$")


class OrderOutput(StrictModel):
    id: str
    customer_name: str
    product: str
    amount: float
    status: str
    delivered_at: str | None


class SearchPolicyInput(StrictModel):
    query: str = Field(min_length=1, max_length=500)


class PolicyOutput(StrictModel):
    id: str
    version: str
    title: str
    content: str
    citation_span: str
    source_uri: str | None = None
    source_hash: str | None = None
    chunk_id: str | None = None


class EligibilityInput(StrictModel):
    order_id: str = Field(pattern=r"^SO-\d{4}$")
    policy_version: str = Field(min_length=1, max_length=32)


class EligibilityOutput(StrictModel):
    eligible: bool
    reason: str
    days_since_delivery: int | None
    policy_id: str
    policy_version: str
    citation_span: str


class AppointmentInput(StrictModel):
    order_id: str = Field(pattern=r"^SO-\d{4}$")
    reason: str = Field(min_length=1, max_length=200)


class AppointmentOutput(StrictModel):
    appointment_id: str
    order_id: str
    status: Literal["scheduled", "cancelled"]
    duplicate_prevented: bool


class ReportInput(StrictModel):
    order_id: str = Field(pattern=r"^SO-\d{4}$")


class ReportOutput(StrictModel):
    artifact_id: str
    title: str
    duplicate_prevented: bool


class KnowledgeInput(StrictModel):
    query: str = Field(min_length=1, max_length=500)


class KnowledgeEvidence(StrictModel):
    document_key: str
    kind: str
    version: str
    title: str
    content: str
    citation_span: str
    source_uri: str
    source_hash: str
    chunk_id: str
    chunk_position: int
    effective_at: str
    score: float


class KnowledgeOutput(StrictModel):
    evidence: list[KnowledgeEvidence]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    input_model: type[StrictModel]
    output_model: type[StrictModel]
    risk: Literal["read_only", "internal_write", "high_risk_write"]
    required_roles: frozenset[str]
    retry_policy: Literal["never", "safe_only"]


READ_ROLES = frozenset({"viewer", "customer_service", "office"})
WRITE_ROLES = frozenset({"customer_service", "office"})

TOOL_REGISTRY = {
    definition.name: definition
    for definition in [
        ToolDefinition("get_order", GetOrderInput, OrderOutput, "read_only", READ_ROLES, "safe_only"),
        ToolDefinition(
            "search_after_sales_policy", SearchPolicyInput, PolicyOutput, "read_only", READ_ROLES, "safe_only"
        ),
        ToolDefinition(
            "check_return_eligibility", EligibilityInput, EligibilityOutput, "read_only", READ_ROLES, "safe_only"
        ),
        ToolDefinition(
            "create_return_appointment", AppointmentInput, AppointmentOutput, "high_risk_write", WRITE_ROLES, "never"
        ),
        ToolDefinition(
            "cancel_return_appointment", AppointmentInput, AppointmentOutput, "high_risk_write", WRITE_ROLES, "safe_only"
        ),
        ToolDefinition(
            "generate_after_sales_report", ReportInput, ReportOutput, "internal_write", WRITE_ROLES, "never"
        ),
        ToolDefinition("search_knowledge", KnowledgeInput, KnowledgeOutput, "read_only", READ_ROLES, "safe_only"),
    ]
}


def get_tool_definition(tool: str) -> ToolDefinition:
    definition = TOOL_REGISTRY.get(tool)
    if definition is None:
        raise ToolContractError(f"工具 {tool} 不在白名单内。")
    return definition


def authorize_tool(tool: str, roles: list[str]) -> ToolDefinition:
    definition = get_tool_definition(tool)
    if not definition.required_roles.intersection(roles):
        raise ToolAuthorizationError(f"当前角色无权执行工具 {tool}。")
    return definition


def validate_tool_args(tool: str, args: dict) -> dict:
    definition = get_tool_definition(tool)
    try:
        return definition.input_model.model_validate(args).model_dump()
    except ValidationError as exc:
        raise ToolContractError(f"工具 {tool} 的参数未通过 JSON Schema 约束。") from exc


def validate_tool_receipt(tool: str, receipt: dict) -> dict:
    definition = get_tool_definition(tool)
    try:
        return definition.output_model.model_validate(receipt).model_dump()
    except ValidationError as exc:
        raise ToolContractError(f"工具 {tool} 的回执未通过 JSON Schema 约束，已停止交付。") from exc


def list_tool_definitions() -> list[dict]:
    return [
        {
            "name": definition.name,
            "risk": definition.risk,
            "required_roles": sorted(definition.required_roles),
            "retry_policy": definition.retry_policy,
            "input_schema": definition.input_model.model_json_schema(),
            "output_schema": definition.output_model.model_json_schema(),
        }
        for definition in TOOL_REGISTRY.values()
    ]
