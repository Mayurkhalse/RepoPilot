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

    # Neon Object Storage (S3-compatible)
    object_storage_endpoint_url: str = Field(default="", alias="AWS_ENDPOINT_URL_S3")
    object_storage_access_key_id: str = Field(default="", alias="AWS_ACCESS_KEY_ID")
    object_storage_secret_access_key: str = Field(default="", alias="AWS_SECRET_ACCESS_KEY")
    object_storage_region: str = Field(default="", alias="AWS_REGION")
    object_storage_bucket_name: str = Field(default="", alias="OBJECT_STORAGE_BUCKET_NAME")

    # LLM / Embeddings (independently configurable models)
    llm_provider: str = Field(default="gemini", alias="REPOPILOT_LLM_PROVIDER")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_chat_model: str = Field(default="", alias="GEMINI_CHAT_MODEL")
    gemini_embedding_model: str = Field(default="", alias="GEMINI_EMBEDDING_MODEL")

    # GitHub App
    github_app_id: str = Field(default="", alias="REPOPILOT_GITHUB_APP_ID")
    github_app_private_key: str = Field(default="", alias="GITHUB_APP_PRIVATE_KEY")
    github_webhook_secret: str = Field(default="", alias="GITHUB_WEBHOOK_SECRET")
    bot_login: str = Field(default="", alias="REPOPILOT_BOT_LOGIN")

    # Dashboard OAuth & session settings (optional until dashboard live mode is enabled)
    github_oauth_client_id: str = Field(default="", alias="GITHUB_OAUTH_CLIENT_ID")
    github_oauth_client_secret: str = Field(default="", alias="GITHUB_OAUTH_CLIENT_SECRET")
    github_oauth_redirect_uri: str = Field(default="", alias="GITHUB_OAUTH_REDIRECT_URI")
    dashboard_origin: str = Field(default="http://localhost:3000", alias="DASHBOARD_ORIGIN")
    dashboard_session_ttl_seconds: int = Field(
        default=24 * 3600, ge=300, alias="DASHBOARD_SESSION_TTL_SECONDS"
    )
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    cookie_samesite: str = Field(default="lax", alias="COOKIE_SAMESITE")
    auth_permission_cache_ttl_seconds: int = Field(
        default=300, ge=0, alias="AUTH_PERMISSION_CACHE_TTL_SECONDS"
    )
    github_app_user_auth_enabled: bool = Field(default=False, alias="GITHUB_APP_USER_AUTH_ENABLED")
    token_encryption_key: str = Field(default="", alias="TOKEN_ENCRYPTION_KEY")
    notification_webhook_url: str = Field(default="", alias="NOTIFICATION_WEBHOOK_URL")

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
    # Sandbox execution gate (default False — non-OS-isolated arbitrary execution disabled)
    sandbox_execution_enabled: bool = Field(default=False, alias="SANDBOX_EXECUTION_ENABLED")
    # MergeExecutor PR-creation gate (default False — never enables automatic merging)
    merge_executor_enabled: bool = Field(default=False, alias="MERGE_EXECUTOR_ENABLED")
    # Require proposal approver != proposal creator (dual-control, default True)
    merge_executor_require_distinct_approver: bool = Field(
        default=True, alias="MERGE_EXECUTOR_REQUIRE_DISTINCT_APPROVER"
    )
    # Optional digest delivery channels (both disabled by default)
    digest_github_issue_enabled: bool = Field(default=False, alias="DIGEST_GITHUB_ISSUE_ENABLED")
    email_notifications_enabled: bool = Field(default=False, alias="EMAIL_NOTIFICATIONS_ENABLED")
    resend_api_key: str = Field(default="", alias="RESEND_API_KEY")
    email_from: str = Field(default="", alias="EMAIL_FROM")
    email_to: str = Field(default="", alias="EMAIL_TO")

    def missing_production_vars(self) -> list[str]:
        """Return names of missing required environment variables in production."""
        required = {
            "DATABASE_URL": self.database_url,
            "AWS_ENDPOINT_URL_S3": self.object_storage_endpoint_url,
            "AWS_ACCESS_KEY_ID": self.object_storage_access_key_id,
            "AWS_SECRET_ACCESS_KEY": self.object_storage_secret_access_key,
            "AWS_REGION": self.object_storage_region,
            "OBJECT_STORAGE_BUCKET_NAME": self.object_storage_bucket_name,
            "REPOPILOT_GITHUB_APP_ID": self.github_app_id,
            "GITHUB_APP_PRIVATE_KEY": self.github_app_private_key,
            "GITHUB_WEBHOOK_SECRET": self.github_webhook_secret,
            "INTERNAL_TICK_SECRET": self.internal_tick_secret,
        }
        if self.llm_provider.lower() == "gemini":
            required["GEMINI_API_KEY"] = self.gemini_api_key
            required["GEMINI_CHAT_MODEL"] = self.gemini_chat_model
            required["GEMINI_EMBEDDING_MODEL"] = self.gemini_embedding_model
        if self.github_app_user_auth_enabled:
            required["TOKEN_ENCRYPTION_KEY"] = self.token_encryption_key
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
