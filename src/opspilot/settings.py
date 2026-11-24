"""Application settings loaded from environment / .env (no bare os.getenv)."""

from functools import lru_cache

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

    # Storage
    database_url: str = "postgresql://postgres:postgres@localhost:5432/opspilot"
    checkpoint_database_url: str = (
        "postgresql://postgres:postgres@localhost:5432/opspilot_checkpoint"
    )
    redis_url: str = "redis://localhost:6379/0"


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
