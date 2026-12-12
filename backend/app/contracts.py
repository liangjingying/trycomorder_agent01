from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StepProposal(Contract):
    step_id: str = Field(pattern=r"^[a-z_]+$")
    name: str = Field(min_length=1, max_length=100)
    owner: str = Field(min_length=1, max_length=64)
    tool: str = Field(min_length=1, max_length=100)
    depends_on: list[str] = Field(default_factory=list)
    timeout_seconds: float = Field(default=10, gt=0, le=30)
    retry_policy: Literal["never", "safe_only"] = "never"
    compensation: str | None = None
    budget: int = Field(ge=0, le=10)
    acceptance: list[str] = Field(min_length=1, max_length=5)


class StepSpec(StepProposal):
    input_schema: dict
    output_schema: dict


class PlanProposal(Contract):
    schema_version: Literal["1.0"] = "1.0"
    route: Literal["faq", "order_status", "after_sales"]
    total_budget: int = Field(ge=0, le=12)
    max_steps: int = Field(ge=1, le=5)
    loop_window: int = Field(default=8, ge=1, le=32)
    loop_threshold: int = Field(default=3, ge=2, le=8)
    steps: list[StepProposal] = Field(min_length=1, max_length=5)


class PlanSpec(Contract):
    schema_version: Literal["1.0"] = "1.0"
    route: Literal["faq", "order_status", "after_sales"]
    total_budget: int = Field(ge=0, le=12)
    max_steps: int = Field(ge=1, le=5)
    loop_window: int = Field(default=8, ge=1, le=32)
    loop_threshold: int = Field(default=3, ge=2, le=8)
    steps: list[StepSpec] = Field(min_length=1, max_length=5)
