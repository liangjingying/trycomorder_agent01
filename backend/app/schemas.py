from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CreateTaskRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)


class ConfirmTaskRequest(BaseModel):
    confirmed: bool
    idempotency_key: str = Field(min_length=8, max_length=128)


class RetryTaskRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=128)


class HandoffTaskRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class KnowledgeDocumentCreate(BaseModel):
    document_key: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9][a-z0-9-]+$")
    title: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=2, max_length=32, pattern=r"^[a-z0-9_]+$")
    version: str = Field(min_length=1, max_length=32)
    content: str = Field(min_length=1, max_length=100000)
    source_uri: str | None = Field(default=None, max_length=500)
    acl: list[str] = Field(min_length=1, max_length=10)
    effective_at: datetime
    expires_at: datetime | None = None
    is_active: bool = True

    @field_validator("acl")
    @classmethod
    def validate_acl(cls, value: list[str]) -> list[str]:
        allowed = {"customer_service", "office", "viewer"}
        if any(role not in allowed for role in value):
            raise ValueError("ACL 包含未知角色。")
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_schedule(self):
        if self.effective_at.tzinfo is None or (self.expires_at and self.expires_at.tzinfo is None):
            raise ValueError("生效和失效时间必须包含时区。")
        if self.expires_at and self.expires_at <= self.effective_at:
            raise ValueError("失效时间必须晚于生效时间。")
        return self


class KnowledgeDocumentOut(BaseModel):
    id: str
    document_key: str
    title: str
    kind: str
    version: str
    content: str
    source_uri: str
    source_hash: str
    acl: list[str]
    effective_at: datetime
    expires_at: datetime | None
    is_active: bool
    status: str
    chunk_count: int
    created_at: datetime


class KnowledgeActivationRequest(BaseModel):
    is_active: bool


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    kind: str | None = Field(default=None, max_length=32, pattern=r"^[a-z0-9_]+$")
    limit: int = Field(default=3, ge=1, le=10)


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    status: str
    position: int
    output: dict | None
    error: str | None


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    title: str
    content: str
    created_at: datetime


class RunSummaryOut(BaseModel):
    duration_ms: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    tools_finished: int = Field(ge=0)
    tools_failed: int = Field(ge=0)
    tools_timed_out: int = Field(ge=0)
    audit_entries: int = Field(ge=0)
    last_audit_action: str | None
    worker_attempts: int = Field(ge=0)
    cost_metered: bool
    cost_amount: float | None
    retry_advice: str | None
    failed_components: list[str]


class TraceSpanOut(BaseModel):
    id: str
    kind: str
    name: str
    component: str
    status: str
    started_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    details: dict


class TraceAuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    action: str
    user_id: str | None
    created_at: datetime


class TaskTraceOut(BaseModel):
    task_id: str
    trace_id: str
    status: str
    spans: list[TraceSpanOut]
    audit: list[TraceAuditOut]
    failed_components: list[str]


class FailureComponentOut(BaseModel):
    component: str
    count: int = Field(ge=0)


class RecentFailureOut(BaseModel):
    task_id: str
    trace_id: str
    goal: str
    error: str | None
    failed_components: list[str]
    updated_at: datetime


class TraceOverviewOut(BaseModel):
    window_size: int = Field(ge=0)
    total_tasks: int = Field(ge=0)
    by_status: dict[str, int]
    completion_rate: float = Field(ge=0, le=1)
    tool_calls: int = Field(ge=0)
    tool_failures: int = Field(ge=0)
    avg_duration_ms: int | None = Field(ge=0)
    p50_duration_ms: int | None = Field(ge=0)
    p95_duration_ms: int | None = Field(ge=0)
    failed_components: list[FailureComponentOut]
    recent_failures: list[RecentFailureOut]


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    trace_id: str
    goal: str
    status: str
    risk_level: str
    context: dict
    result: dict | None
    confirmation_preview: dict | None
    retry_of_id: str | None
    retry_attempt: int
    error: str | None
    created_at: datetime
    updated_at: datetime
    steps: list[StepOut] = []
    artifacts: list[ArtifactOut] = []
    summary: RunSummaryOut | None = None


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    customer_name: str
    product: str
    amount: float
    status: str
    delivered_at: datetime | None
