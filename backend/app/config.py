from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    app_name: str = "协同 Agent 工作台"
    database_url: str = f"sqlite:///{(BASE_DIR / 'agent.db').as_posix()}"
    checkpoint_database_url: str = f"sqlite:///{(BASE_DIR / 'checkpoints.db').as_posix()}"
    database_ready_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    orchestrator: Literal["langgraph", "legacy"] = "langgraph"
    business_adapter: Literal["local", "http"] = "local"
    business_http_base_url: str | None = None
    business_http_api_key: str | None = None
    business_http_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    tool_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    worker_mode: Literal["embedded", "external"] = "embedded"
    worker_id: str | None = None
    worker_poll_interval_seconds: float = Field(default=0.1, ge=0.05, le=5)
    worker_lease_seconds: float = Field(default=15.0, gt=0, le=300)
    worker_coordination_provider: Literal["database", "redis"] = "database"
    model_provider: Literal["rules", "openai"] = "rules"
    model_base_url: str = "https://api.openai.com/v1"
    model_name: str | None = None
    model_api_key: str | None = None
    model_timeout_seconds: float = 30.0
    embedding_provider: Literal["none", "openai"] = "none"
    embedding_model_name: str | None = None
    knowledge_tenant_id: str = "tenant-a"
    knowledge_roles: str = "customer_service,office,viewer"
    jwt_secret: str = "local-demo-only-not-for-production"
    jwt_expire_minutes: int = Field(default=15, ge=1, le=480)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=30)
    auth_cookie_name: str = "proposal_one_refresh"
    auth_cookie_secure: bool = False
    security_hsts_enabled: bool = False
    login_max_failures: int = Field(default=5, ge=1, le=20)
    login_lockout_minutes: int = Field(default=5, ge=1, le=1440)
    auth_state_provider: Literal["database", "redis"] = "database"
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_key_prefix: str = "proposal-one-agent"
    redis_timeout_seconds: float = Field(default=1.0, gt=0, le=10)
    artifact_storage_provider: Literal["database", "filesystem", "s3"] = "database"
    artifact_filesystem_root: str = str(BASE_DIR / "artifacts")
    artifact_s3_bucket: str | None = None
    artifact_s3_region: str | None = None
    artifact_s3_endpoint_url: str | None = None
    artifact_s3_key_prefix: str = "agent-artifacts"
    artifact_storage_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    otel_enabled: bool = False
    otel_service_name: str = "proposal-one-agent"
    otel_exporter_otlp_endpoint: str = "http://127.0.0.1:4318/v1/traces"
    otel_exporter_otlp_headers: str | None = None
    otel_sampling_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    otel_export_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    model_config = SettingsConfigDict(env_prefix="AGENT_")


settings = Settings()
