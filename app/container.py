"""Centralized dependency composition layer for the FastAPI / Render backend.

Creates and owns a single PostgreSQL pool, store, durable job queue, R2 object store,
LLM/embedding client, GitHub installation-token provider, and background worker.
Never falls back silently to AWS S3 when Cloudflare R2 is misconfigured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.github_auth import InstallationTokenProvider
from app.settings import AppSettings
from app.worker import DurableJobWorker, build_default_processor
from core.errors import ExternalServiceError
from core.gemini_client import GeminiLLMClient
from core.job_queue import PostgresJobQueue
from core.postgres_store import PostgresStore, apply_schema, create_connection_pool
from core.s3 import BotoS3Store


def build_object_store(settings: AppSettings) -> BotoS3Store | None:
    """Build Cloudflare R2 ObjectStore; fail closed on partial configuration."""
    fields = {
        "R2_ENDPOINT_URL": settings.r2_endpoint_url,
        "R2_BUCKET_NAME": settings.r2_bucket_name,
        "R2_ACCESS_KEY_ID": settings.r2_access_key_id,
        "R2_SECRET_ACCESS_KEY": settings.r2_secret_access_key,
    }
    present = [k for k, v in fields.items() if str(v).strip()]
    if not present:
        return None
    missing = [k for k, v in fields.items() if not str(v).strip()]
    if missing:
        raise ExternalServiceError(
            f"Incomplete Cloudflare R2 configuration; missing: {', '.join(missing)}"
        )
    return BotoS3Store.for_r2(
        bucket_name=settings.r2_bucket_name,
        endpoint_url=settings.r2_endpoint_url,
        access_key_id=settings.r2_access_key_id,
        secret_access_key=settings.r2_secret_access_key,
    )


def build_llm_client(settings: AppSettings) -> Any | None:
    """Build configured LLM + embedding client (Gemini in free-deployment mode)."""
    provider = settings.llm_provider.lower().strip()
    if provider == "gemini":
        if not settings.gemini_api_key.strip():
            return None
        if not settings.gemini_chat_model.strip():
            raise ExternalServiceError("GEMINI_CHAT_MODEL must be configured for Gemini provider")
        return GeminiLLMClient(
            api_key=settings.gemini_api_key,
            model_id=settings.gemini_chat_model,
            embedding_model_id=settings.gemini_embedding_model,
        )
    if provider == "none":
        return None
    raise ExternalServiceError(f"Unsupported REPOPILOT_LLM_PROVIDER: '{provider}'")


@dataclass
class BackendContainer:
    """Owns initialized backend services and supports deterministic shutdown."""

    settings: AppSettings
    pool: Any | None = None
    owns_pool: bool = False
    store: Any | None = None
    object_store: Any | None = None
    job_queue: Any | None = None
    llm_client: Any | None = None
    owns_llm: bool = False
    token_provider: InstallationTokenProvider | None = None
    worker: DurableJobWorker | None = None

    def close(self) -> None:
        if self.worker is not None:
            self.worker.stop()
        if self.owns_llm and self.llm_client is not None and hasattr(self.llm_client, "close"):
            self.llm_client.close()
        if self.owns_pool and self.pool is not None and hasattr(self.pool, "close"):
            self.pool.close()


def build_container(
    settings: AppSettings,
    *,
    pool: Any | None = None,
    store: Any | None = None,
    object_store: Any | None = None,
    job_queue: Any | None = None,
    llm_client: Any | None = None,
    token_provider: InstallationTokenProvider | None = None,
    worker: DurableJobWorker | None = None,
    initialize_schema: bool = True,
) -> BackendContainer:
    """Compose all backend dependencies from a single `AppSettings` source."""
    settings.validate_for_production()

    active_pool = pool
    owns_pool = False
    active_store = store
    active_queue = job_queue

    if active_pool is None and active_store is None and settings.database_url.strip():
        active_pool = create_connection_pool(
            settings.database_url,
            min_size=settings.db_pool_min_size,
            max_size=settings.db_pool_max_size,
        )
        owns_pool = True

    if active_pool is not None and initialize_schema:
        with active_pool.connection() as conn:
            apply_schema(conn)

    if active_store is None and active_pool is not None:
        active_store = PostgresStore(active_pool)

    if active_queue is None and active_pool is not None:
        active_queue = PostgresJobQueue(active_pool, max_attempts=settings.worker_max_attempts)

    active_objects = object_store if object_store is not None else build_object_store(settings)

    active_llm = llm_client
    owns_llm = False
    if active_llm is None:
        active_llm = build_llm_client(settings)
        owns_llm = active_llm is not None

    active_tokens = token_provider
    if active_tokens is None and settings.github_app_id and settings.github_app_private_key:
        active_tokens = InstallationTokenProvider(
            app_id=settings.github_app_id,
            private_key_pem=settings.github_app_private_key,
        )

    active_worker = worker
    if (
        active_worker is None
        and settings.worker_enabled
        and active_queue is not None
        and active_store is not None
        and active_objects is not None
    ):
        processor = build_default_processor(
            store=active_store,
            object_store=active_objects,
            llm_client=active_llm,
            github_app_id=settings.github_app_id,
            github_app_private_key=settings.github_app_private_key,
            token_provider=active_tokens,
        )
        active_worker = DurableJobWorker(
            active_queue,
            processor,
            poll_seconds=settings.worker_poll_seconds,
            lease_seconds=settings.worker_lease_seconds,
        )

    return BackendContainer(
        settings=settings,
        pool=active_pool,
        owns_pool=owns_pool,
        store=active_store,
        object_store=active_objects,
        job_queue=active_queue,
        llm_client=active_llm,
        owns_llm=owns_llm,
        token_provider=active_tokens,
        worker=active_worker,
    )
