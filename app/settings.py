"""Environment settings for the FastAPI / Render deployment (free-deployment branch)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    """Typed environment settings with explicit secret validation for production."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Application
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # PostgreSQL (Neon-compatible)
    database_url: str = Field(default="", alias="DATABASE_URL")
    db_pool_min_size: int = Field(default=1, ge=1, alias="DB_POOL_MIN_SIZE")
    db_pool_max_size: int = Field(default=5, ge=1, alias="DB_POOL_MAX_SIZE")

    # Cloudflare R2 (S3-compatible)
    r2_endpoint_url: str = Field(default="", alias="R2_ENDPOINT_URL")
    r2_bucket_name: str = Field(default="", alias="R2_BUCKET_NAME")
    r2_access_key_id: str = Field(default="", alias="R2_ACCESS_KEY_ID")
    r2_secret_access_key: str = Field(default="", alias="R2_SECRET_ACCESS_KEY")

    # LLM / Embeddings (independently configurable models)
    llm_provider: str = Field(default="gemini", alias="REPOPILOT_LLM_PROVIDER")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_chat_model: str = Field(default="", alias="GEMINI_CHAT_MODEL")
    gemini_embedding_model: str = Field(default="", alias="GEMINI_EMBEDDING_MODEL")

    # GitHub App
    github_app_id: str = Field(default="", alias="REPOPILOT_GITHUB_APP_ID")
    github_app_private_key: str = Field(default="", alias="GITHUB_APP_PRIVATE_KEY")
    github_webhook_secret: str = Field(default="", alias="GITHUB_WEBHOOK_SECRET")

    # Internal scheduling
    internal_tick_secret: str = Field(default="", alias="INTERNAL_TICK_SECRET")

    # Worker settings
    worker_enabled: bool = Field(default=True, alias="WORKER_ENABLED")
    worker_poll_seconds: float = Field(default=2.0, gt=0.0, alias="WORKER_POLL_SECONDS")
    worker_lease_seconds: int = Field(default=120, ge=10, alias="WORKER_LEASE_SECONDS")
    worker_max_attempts: int = Field(default=5, ge=1, alias="WORKER_MAX_ATTEMPTS")

    # Merge execution safety invariant
    require_explicit_merge_approval: bool = Field(
        default=True, alias="REPOPILOT_REQUIRE_EXPLICIT_MERGE_APPROVAL"
    )

    def missing_production_vars(self) -> list[str]:
        """Return names of missing required environment variables in production."""
        required = {
            "DATABASE_URL": self.database_url,
            "R2_ENDPOINT_URL": self.r2_endpoint_url,
            "R2_BUCKET_NAME": self.r2_bucket_name,
            "R2_ACCESS_KEY_ID": self.r2_access_key_id,
            "R2_SECRET_ACCESS_KEY": self.r2_secret_access_key,
            "REPOPILOT_GITHUB_APP_ID": self.github_app_id,
            "GITHUB_APP_PRIVATE_KEY": self.github_app_private_key,
            "GITHUB_WEBHOOK_SECRET": self.github_webhook_secret,
            "INTERNAL_TICK_SECRET": self.internal_tick_secret,
        }
        if self.llm_provider.lower() == "gemini":
            required["GEMINI_API_KEY"] = self.gemini_api_key
            required["GEMINI_CHAT_MODEL"] = self.gemini_chat_model
            required["GEMINI_EMBEDDING_MODEL"] = self.gemini_embedding_model
        return [name for name, val in required.items() if not str(val).strip()]

    def validate_for_production(self) -> None:
        """Fail closed at startup when APP_ENV=production lacks required settings."""
        if self.app_env.lower() != "production":
            return
        missing = self.missing_production_vars()
        if missing:
            raise ValueError(
                f"Missing required production environment variables: {', '.join(missing)}"
            )
