"""Application settings loaded from environment / .env (no bare os.getenv)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated configuration. Secrets default to empty and fail at client init."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM gateway (opencode zen/go)
    opencode_api_key: str = ""
    opencode_base_url: str = "https://opencode.ai/zen/go"

    # Model routing
    model_triage: str = "deepseek-v4.1-flash"
    model_logs: str = "deepseek-v4.1-flash[1M]"
    model_diagnose: str = "glm-5.3"
    model_plan: str = "glm-5.3-flash[1M]"
    model_fallback: str = "deepseek-v4.1-flash"
    model_timeout_s: float = Field(default=30.0, gt=0)
    model_max_retries: int = Field(default=2, ge=0)
    model_retry_base_delay_s: float = Field(default=0.5, ge=0)

    # Read-only tools
    loki_url: str = "http://localhost:3100"
    mcp_prometheus_command: str = "mcp-prometheus"
    mcp_prometheus_args: list[str] = Field(default_factory=list)

    # Investigation (T04)
    investigation_single_agent: bool = False
    investigation_budget_tokens: int = Field(default=8000, gt=0)
    investigation_max_steps: int = Field(default=8, gt=0)
    investigation_timeout_s: float = Field(default=30.0, gt=0)
    investigation_no_gain_limit: int = Field(default=2, ge=1)

    # Context + diagnosis (T05)
    context_token_budget: int = Field(default=12000, gt=0)
    context_compaction_threshold: float = Field(default=0.8, gt=0, le=1)
    diagnose_confidence_threshold: float = Field(default=0.7, ge=0, le=1)
    diagnose_max_rounds: int = Field(default=3, ge=1)
    diagnose_token_budget: int = Field(default=24000, gt=0)

    # RAG + planner (T06)
    rag_top_k: int = Field(default=8, ge=1, le=50)
    rag_candidate_k: int = Field(default=20, ge=1, le=200)
    rag_rrf_k: int = Field(default=60, ge=1)
    rag_rerank: bool = True
    rag_rerank_timeout_s: float = Field(default=2.0, gt=0)
    rag_parent_expand: bool = True
    rag_sufficiency_min_coverage: float = Field(default=1.0, ge=0, le=1)
    rag_tenant: str = "default"
    rag_principal_user_id: str = "opspilot"
    rag_principal_roles: list[str] = Field(default_factory=lambda: ["oncall"])
    rag_allowed_services: list[str] = Field(default_factory=lambda: ["svc-a"])

    # HITL approvals + sweeper (T07)
    approval_sla_l1_s: float = Field(default=1800.0, gt=0)
    approval_sla_l2_s: float = Field(default=900.0, gt=0)
    sweeper_interval_s: float = Field(default=5.0, gt=0)
    sweeper_batch_limit: int = Field(default=100, ge=1)

    # Executor + sandbox (T08)
    exec_allowed_services: list[str] = Field(default_factory=lambda: ["svc-a"])
    exec_allowed_namespaces: list[str] = Field(default_factory=lambda: ["prod"])
    exec_max_replicas: int = Field(default=10, ge=1)
    exec_sandbox_timeout_s: float = Field(default=5.0, gt=0)

    # RBAC / auth (T11)
    auth_secret_key: str = "opspilot-dev-secret-change-me"
    auth_token_ttl_s: float = Field(default=3600.0, gt=0)
    auth_reauth_ttl_s: float = Field(default=300.0, gt=0)
    auth_users: list[dict[str, object]] = Field(default_factory=list)
    notification_channels: list[dict[str, object]] = Field(default_factory=list)

    # Ingest pipeline + streams (T10)
    ingest_dedup_window_s: float = Field(default=600.0, gt=0)
    ingest_flapping_window_s: float = Field(default=600.0, gt=0)
    ingest_flapping_min_flips: int = Field(default=5, ge=1)
    ingest_flapping_cooldown_s: float = Field(default=600.0, ge=0)
    ingest_jaccard_threshold: float = Field(default=0.5, gt=0, le=1)
    ingest_silence_rules: list[dict[str, object]] = Field(default_factory=list)
    ingest_inhibition_rules: list[dict[str, object]] = Field(default_factory=list)
    stream_group: str = "workers"
    stream_consumer_name: str = "worker-1"
    stream_max_delivery: int = Field(default=5, ge=1)
    stream_retry_base_delay_s: float = Field(default=0.5, ge=0)
    stream_reclaim_idle_ms: int = Field(default=60000, ge=0)
    stream_block_ms: int = Field(default=1000, ge=0)
    stream_read_count: int = Field(default=10, ge=1)

    # Storage
    database_url: str = "postgresql://postgres:postgres@localhost:5432/opspilot"
    checkpoint_database_url: str = (
        "postgresql://postgres:postgres@localhost:5432/opspilot_checkpoint"
    )
    checkpoint_schema: str = "langgraph"
    checkpoint_pool_min_size: int = Field(default=1, ge=0)
    checkpoint_pool_max_size: int = Field(default=10, ge=1)
    redis_url: str = "redis://localhost:6379/0"
    ingest_api_key: str = ""

    # Observability (T13): Langfuse default, LangSmith optional, OTLP + trace file sinks
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    langsmith_api_key: str = ""
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    otlp_endpoint: str = ""
    observability_trace_file: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
