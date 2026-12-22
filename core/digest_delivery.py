"""Idempotent optional digest delivery helpers (GitHub Issue + Email) for F7.

Both delivery channels are **disabled by default** and never corrupt or block
atomic digest generation.

State machine persisted under ``DIGEST_DELIVERY#{CHANNEL}#{session_id}`` (kept
separate from ``DIGEST#`` archive records so list endpoints stay clean):
  - ``pending``: record initialized, awaiting first attempt.
  - ``in_progress``: exclusive lease held via ``DIGEST_LOCK#{CHANNEL}#{session_id}``.
  - ``delivered``: terminal success; never redelivered.
  - ``retryable_failed``: transient or ambiguous failure; eligible for retry after
    exponential backoff until ``max_attempts`` is exhausted.
  - ``permanent_failed``: terminal validation/permission/4xx failure or exhausted retries.

Delivery guarantees:
  - Email (Resend): at-least-once with provider ``Idempotency-Key`` deduplication.
  - GitHub Issue: at-least-once with pre-create marker reconciliation
    (``<!-- repopilot-digest:{repo_id}:{session_id} -->``) over recent repo issues.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from core.ddb import repo_meta_key, verify_repo_installation_binding
from core.email_provider import EmailDeliveryResult, EmailProvider
from core.errors import AuthorizationError, ExternalServiceError
from core.models import utc_now

DEFAULT_LEASE_SECONDS = 60
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_BASE_SECONDS = 30.0

PermissionPreflightFn = Callable[[int], dict[str, bool]]


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _acquire_lease(
    store: Any,
    *,
    pk: str,
    lock_sk: str,
    lease_seconds: int,
    now: datetime,
) -> str | None:
    """Atomically acquire an exclusive lease lock, reclaiming expired leases via CAS delete."""
    token = uuid.uuid4().hex
    expires_at = (now + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
    lock_item = {
        "PK": pk,
        "SK": lock_sk,
        "job_id": token,
        "expires_at": expires_at,
        "created_at": now.isoformat(),
    }
    if store.put_item(lock_item, if_not_exists=True):
        return token

    existing = store.get_item(pk, lock_sk, consistent_read=True)
    if not isinstance(existing, dict):
        return token if store.put_item(lock_item, if_not_exists=True) else None

    exp = _parse_iso(existing.get("expires_at"))
    if exp is not None and exp > now:
        return None

    stale_token = str(existing.get("job_id") or "")
    try:
        if stale_token:
            store.delete_item(pk, lock_sk, expected_job_id=stale_token)
        else:
            store.delete_item(pk, lock_sk)
    except ExternalServiceError:
        return None
    return token if store.put_item(lock_item, if_not_exists=True) else None


def _release_lease(store: Any, *, pk: str, lock_sk: str, token: str) -> None:
    try:
        store.delete_item(pk, lock_sk, expected_job_id=token)
    except Exception:  # noqa: BLE001 - best-effort release; lease TTL is fallback
        return None


def _backoff_iso(now: datetime, attempts: int, base_seconds: float) -> str:
    delay = min(3600.0, float(base_seconds) * (2 ** max(0, attempts - 1)))
    return (now + timedelta(seconds=delay)).isoformat()


def _is_permanent_github_error(exc: Exception) -> bool:
    if isinstance(exc, AuthorizationError):
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code is None and hasattr(exc, "response"):
        status_code = getattr(exc.response, "status_code", None)
    if isinstance(status_code, int):
        return 400 <= status_code < 500 and status_code != 429
    msg = str(exc).lower()
    if any(
        needle in msg
        for needle in (
            "missing_installation_binding",
            "missing_issues_write_permission",
            "github_write_client_unavailable",
            "403",
            "401",
            "404",
            "422",
        )
    ):
        return True
    return False


def _digest_marker(repo_id: str, session_id: str) -> str:
    return f"<!-- repopilot-digest:{repo_id}:{session_id} -->"


def check_installation_issues_write_permission(
    inst_id: int,
    *,
    token_provider: Any | None = None,
    github_app_id: str = "",
    github_app_private_key: str = "",
    transport: Any | None = None,
) -> dict[str, bool]:
    """Shared fail-closed check for GitHub App ``issues:write`` permission.

    Uses ``token_provider.get_permissions(inst_id)`` when exposed, otherwise falls
    back to ``GET /app/installations/{inst_id}`` authenticated with the App JWT.
    Returns ``{}`` (denied) on missing credentials, API errors, or malformed data.
    Never requests or checks ``contents:write``.
    """
    if inst_id <= 0:
        return {}
    if token_provider is not None and hasattr(token_provider, "get_permissions"):
        try:
            raw_perms = token_provider.get_permissions(inst_id)
        except Exception:  # noqa: BLE001 - fail closed on provider error
            return {}
        if not isinstance(raw_perms, dict):
            return {}
        return {"issues:write": raw_perms.get("issues") == "write"}

    if not github_app_id or not github_app_private_key:
        return {}
    import httpx

    from core.github_client import create_github_app_jwt

    try:
        app_jwt = create_github_app_jwt(github_app_id, github_app_private_key)
        with httpx.Client(timeout=10.0, transport=transport) as client:
            resp = client.get(
                f"https://api.github.com/app/installations/{inst_id}",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                },
            )
        if resp.status_code != 200:
            return {}
        data = resp.json()
        raw_perms = data.get("permissions") if isinstance(data, dict) else None
        if not isinstance(raw_perms, dict):
            return {}
        return {"issues:write": raw_perms.get("issues") == "write"}
    except Exception:  # noqa: BLE001 - fail closed on JWT/HTTP/JSON error
        return {}


RECONCILE_PAGE_SIZE = 50
RECONCILE_MAX_PAGES = 3  # Bounded ceiling: up to 150 most recent issues


def _find_existing_digest_issue(
    gh: Any,
    full_name: str,
    marker: str,
    *,
    per_page: int = RECONCILE_PAGE_SIZE,
    max_pages: int = RECONCILE_MAX_PAGES,
) -> tuple[dict[str, Any] | None, str | None]:
    """Search up to ``max_pages * per_page`` recent issues for ``marker``.

    Returns ``(matched_issue, error_reason)``. When ``error_reason`` is non-None,
    reconciliation could not establish that creating a new issue is safe.
    """
    if not hasattr(gh, "list_issues"):
        return None, None
    bounded_per_page = max(1, min(100, int(per_page)))
    bounded_max_pages = max(1, min(5, int(max_pages)))
    for page in range(1, bounded_max_pages + 1):
        try:
            try:
                issues = gh.list_issues(
                    full_name, state="all", per_page=bounded_per_page, page=page
                )
            except TypeError:
                if page > 1:
                    break
                issues = gh.list_issues(full_name, state="all", per_page=bounded_per_page)
        except Exception as exc:  # noqa: BLE001 - report error so caller avoids duplicate create
            return None, f"reconcile_failed:{type(exc).__name__}"
        if not isinstance(issues, list) or not issues:
            break
        for item in issues:
            if not isinstance(item, dict):
                continue
            if "pull_request" in item:
                continue
            if marker in str(item.get("body") or ""):
                return item, None
        if len(issues) < bounded_per_page:
            break
    return None, None


def _check_issues_write_permission(
    inst_id: int,
    permission_preflight: PermissionPreflightFn | None,
) -> tuple[bool, str | None]:
    """Fail-closed permission check when a preflight callback is supplied."""
    if permission_preflight is None:
        return True, None
    try:
        perms = permission_preflight(inst_id)
    except Exception:  # noqa: BLE001 - fail closed on preflight error
        return False, "permission_preflight_error"
    if not isinstance(perms, dict):
        return False, "permission_preflight_malformed"
    if perms.get("issues:write") is not True:
        return False, "missing_issues_write_permission"
    return True, None


def _begin_delivery_attempt(
    store: Any,
    *,
    pk: str,
    dedup_sk: str,
    lock_sk: str,
    repo_id: str,
    session_id: str,
    channel: str,
    max_attempts: int,
    lease_seconds: int,
    now: datetime,
) -> tuple[str | None, dict[str, Any] | None, int]:
    """Claim exclusive delivery slot and transition state to ``in_progress``."""
    existing = store.get_item(pk, dedup_sk, consistent_read=True)
    if isinstance(existing, dict):
        st = str(existing.get("status") or "")
        if st in {"delivered", "sent"}:
            return None, {**existing, "status": "delivered", "idempotentHit": True}, 0
        if st == "permanent_failed":
            return None, {**existing, "status": "permanent_failed", "idempotentHit": True}, 0
        if st == "retryable_failed":
            if int(existing.get("attempts") or 0) >= max_attempts:
                record = {
                    **existing,
                    "status": "permanent_failed",
                    "error": existing.get("error") or "retry_exhausted",
                    "updated_at": now.isoformat(),
                }
                store.put_item(record)
                return None, {**record, "idempotentHit": True}, int(existing.get("attempts") or 0)
            next_retry = _parse_iso(existing.get("next_retry_at"))
            if next_retry is not None and next_retry > now:
                return None, {**existing, "idempotentHit": True}, int(existing.get("attempts") or 0)

    lease_token = _acquire_lease(
        store, pk=pk, lock_sk=lock_sk, lease_seconds=lease_seconds, now=now
    )
    if lease_token is None:
        cur = store.get_item(pk, dedup_sk, consistent_read=True) or {}
        return (
            None,
            {
                **cur,
                "status": "in_progress",
                "idempotentHit": True,
            },
            int(cur.get("attempts") or 0),
        )

    # Re-read under exclusive lease to prevent TOCTOU races.
    existing = store.get_item(pk, dedup_sk, consistent_read=True)
    if isinstance(existing, dict):
        st = str(existing.get("status") or "")
        if st in {"delivered", "sent", "permanent_failed"}:
            _release_lease(store, pk=pk, lock_sk=lock_sk, token=lease_token)
            norm = "delivered" if st in {"delivered", "sent"} else "permanent_failed"
            return None, {**existing, "status": norm, "idempotentHit": True}, 0
        if st == "retryable_failed":
            if int(existing.get("attempts") or 0) >= max_attempts:
                record = {
                    **existing,
                    "status": "permanent_failed",
                    "error": existing.get("error") or "retry_exhausted",
                    "updated_at": now.isoformat(),
                }
                store.put_item(record)
                _release_lease(store, pk=pk, lock_sk=lock_sk, token=lease_token)
                return None, {**record, "idempotentHit": True}, int(existing.get("attempts") or 0)
            next_retry = _parse_iso(existing.get("next_retry_at"))
            if next_retry is not None and next_retry > now:
                _release_lease(store, pk=pk, lock_sk=lock_sk, token=lease_token)
                return None, {**existing, "idempotentHit": True}, int(existing.get("attempts") or 0)
        attempts = int(existing.get("attempts") or 0) + 1
        created_at = str(existing.get("created_at") or now.isoformat())
    else:
        attempts = 1
        created_at = now.isoformat()

    store.put_item(
        {
            "PK": pk,
            "SK": dedup_sk,
            "repo_id": repo_id,
            "session_id": session_id,
            "channel": channel,
            "status": "in_progress",
            "attempts": attempts,
            "max_attempts": max_attempts,
            "lease_owner": lease_token,
            "lease_expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
            "created_at": created_at,
            "updated_at": now.isoformat(),
        }
    )
    return lease_token, None, attempts


def deliver_digest_github_issue(
    *,
    store: Any,
    repo_id: str,
    session_id: str,
    title: str,
    markdown_body: str,
    enabled: bool = False,
    gh_write_factory: Any | None = None,
    permission_preflight: PermissionPreflightFn | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    now_fn: Callable[[], datetime] = utc_now,
) -> dict[str, Any]:
    """Post a welcome-back digest as a GitHub issue with lease & marker reconciliation."""
    if not enabled:
        return {"status": "skipped_disabled", "issueUrl": None}

    pk = f"REPO#{repo_id}"
    dedup_sk = f"DIGEST_DELIVERY#ISSUE#{session_id}"
    lock_sk = f"DIGEST_LOCK#ISSUE#{session_id}"
    now = now_fn()

    lease_token, short_circuit, attempts = _begin_delivery_attempt(
        store,
        pk=pk,
        dedup_sk=dedup_sk,
        lock_sk=lock_sk,
        repo_id=repo_id,
        session_id=session_id,
        channel="github_issue",
        max_attempts=max_attempts,
        lease_seconds=lease_seconds,
        now=now,
    )
    if short_circuit is not None:
        return {
            "status": str(short_circuit.get("status") or "in_progress"),
            "issueUrl": short_circuit.get("issue_url"),
            "error": short_circuit.get("error"),
            "attempts": int(short_circuit.get("attempts") or 0),
            "idempotentHit": True,
        }
    if lease_token is None:
        return {
            "status": "in_progress",
            "issueUrl": None,
            "error": "lease_unavailable",
            "attempts": attempts,
            "idempotentHit": True,
        }

    marker = _digest_marker(repo_id, session_id)
    body_with_marker = f"{markdown_body[:59_500]}\n\n{marker}"

    def _finish(
        status: str,
        *,
        issue_url: str | None = None,
        error: str | None = None,
        next_retry_at: str | None = None,
        reconciled: bool = False,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "PK": pk,
            "SK": dedup_sk,
            "repo_id": repo_id,
            "session_id": session_id,
            "channel": "github_issue",
            "status": status,
            "attempts": attempts,
            "max_attempts": max_attempts,
            "digest_marker": marker,
            "updated_at": now_fn().isoformat(),
        }
        if issue_url:
            record["issue_url"] = issue_url
        if error:
            record["error"] = error
        if next_retry_at:
            record["next_retry_at"] = next_retry_at
        if reconciled:
            record["reconciled"] = True
        store.put_item(record)
        _release_lease(store, pk=pk, lock_sk=lock_sk, token=lease_token)
        out: dict[str, Any] = {
            "status": status,
            "issueUrl": issue_url,
            "attempts": attempts,
        }
        if error:
            out["error"] = error
        if next_retry_at:
            out["nextRetryAt"] = next_retry_at
        if reconciled:
            out["reconciled"] = True
        return out

    binding = store.get_item(*repo_meta_key(repo_id), consistent_read=True)
    if not isinstance(binding, dict):
        return _finish("permanent_failed", error="missing_installation_binding")

    inst_id = int(binding.get("installation_id") or 0)
    full_name = str(binding.get("full_name") or "")
    if inst_id <= 0 or not full_name:
        return _finish("permanent_failed", error="incomplete_installation_binding")

    try:
        verify_repo_installation_binding(store, repo_id, inst_id)
    except Exception as exc:  # noqa: BLE001 - permanent binding/auth failure
        return _finish("permanent_failed", error=type(exc).__name__)

    perm_ok, perm_err = _check_issues_write_permission(inst_id, permission_preflight)
    if not perm_ok:
        return _finish("permanent_failed", error=perm_err or "missing_issues_write_permission")

    if gh_write_factory is None:
        return _finish("permanent_failed", error="github_write_client_unavailable")

    gh: Any | None = None
    try:
        gh = gh_write_factory(repo_id, inst_id)
        existing_issue, reconcile_err = _find_existing_digest_issue(gh, full_name, marker)
        if reconcile_err is not None:
            if attempts >= max_attempts:
                return _finish("permanent_failed", error=f"retry_exhausted:{reconcile_err}")
            return _finish(
                "retryable_failed",
                error=reconcile_err,
                next_retry_at=_backoff_iso(now_fn(), attempts, backoff_base_seconds),
            )
        if existing_issue is not None:
            return _finish(
                "delivered",
                issue_url=str(existing_issue.get("html_url") or ""),
                reconciled=True,
            )
        resp = gh.create_issue(full_name, title=title[:200], body=body_with_marker)
        issue_url = str(resp.get("html_url") or "") if isinstance(resp, dict) else ""
        return _finish("delivered", issue_url=issue_url or None)
    except Exception as exc:  # noqa: BLE001 - classify transient vs permanent safely
        err = type(exc).__name__
        if _is_permanent_github_error(exc):
            return _finish("permanent_failed", error=err)
        if attempts >= max_attempts:
            return _finish("permanent_failed", error=f"retry_exhausted:{err}")
        return _finish(
            "retryable_failed",
            error=err,
            next_retry_at=_backoff_iso(now_fn(), attempts, backoff_base_seconds),
        )
    finally:
        if gh is not None and hasattr(gh, "close"):
            gh.close()


def deliver_digest_email(
    *,
    store: Any,
    email_provider: EmailProvider,
    repo_id: str,
    session_id: str,
    to_address: str,
    subject: str,
    text_body: str,
    enabled: bool = False,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    now_fn: Callable[[], datetime] = utc_now,
) -> EmailDeliveryResult:
    """Send a welcome-back digest email with durable lease, retries, and idempotency key."""
    if not enabled:
        return EmailDeliveryResult(
            sent=False, status="skipped_disabled", provider=email_provider.provider_name
        )

    pk = f"REPO#{repo_id}"
    dedup_sk = f"DIGEST_DELIVERY#EMAIL#{session_id}"
    lock_sk = f"DIGEST_LOCK#EMAIL#{session_id}"
    now = now_fn()

    lease_token, short_circuit, attempts = _begin_delivery_attempt(
        store,
        pk=pk,
        dedup_sk=dedup_sk,
        lock_sk=lock_sk,
        repo_id=repo_id,
        session_id=session_id,
        channel="email",
        max_attempts=max_attempts,
        lease_seconds=lease_seconds,
        now=now,
    )
    if short_circuit is not None:
        st = str(short_circuit.get("status") or "in_progress")
        return EmailDeliveryResult(
            sent=st in {"delivered", "sent"},
            status=st,
            provider=email_provider.provider_name,
            message_id=short_circuit.get("message_id"),
            error=short_circuit.get("error"),
            retryable=st == "retryable_failed",
        )
    if lease_token is None:
        return EmailDeliveryResult(
            sent=False,
            status="in_progress",
            provider=email_provider.provider_name,
            error="lease_unavailable",
        )

    try:
        result = email_provider.send_email(
            to_address=to_address,
            subject=subject,
            text_body=text_body,
            idempotency_key=f"digest#{repo_id}#{session_id}",
        )
    except Exception as exc:  # noqa: BLE001 - treat unexpected provider error as retryable
        result = EmailDeliveryResult(
            sent=False,
            status="retryable_failed",
            provider=email_provider.provider_name,
            error=type(exc).__name__,
            retryable=True,
        )

    if result.sent:
        final_status = "delivered"
        next_retry_at: str | None = None
        err: str | None = None
        retryable = False
    elif result.status in {"skipped_disabled"}:
        final_status = "skipped_disabled"
        next_retry_at = None
        err = None
        retryable = False
    elif result.status in {"skipped_unconfigured", "permanent_failed"} or not result.retryable:
        final_status = "permanent_failed"
        next_retry_at = None
        err = result.error or result.status
        retryable = False
    elif attempts >= max_attempts:
        final_status = "permanent_failed"
        next_retry_at = None
        err = f"retry_exhausted:{result.error or 'transient_error'}"
        retryable = False
    else:
        final_status = "retryable_failed"
        next_retry_at = _backoff_iso(now_fn(), attempts, backoff_base_seconds)
        err = result.error or "transient_error"
        retryable = True

    record: dict[str, Any] = {
        "PK": pk,
        "SK": dedup_sk,
        "repo_id": repo_id,
        "session_id": session_id,
        "channel": "email",
        "status": final_status,
        "provider": result.provider,
        "attempts": attempts,
        "max_attempts": max_attempts,
        "updated_at": now_fn().isoformat(),
    }
    if result.message_id:
        record["message_id"] = result.message_id
    if err:
        record["error"] = err
    if next_retry_at:
        record["next_retry_at"] = next_retry_at
    store.put_item(record)
    _release_lease(store, pk=pk, lock_sk=lock_sk, token=lease_token)

    return EmailDeliveryResult(
        sent=final_status == "delivered",
        status=final_status,
        provider=result.provider,
        message_id=result.message_id,
        error=err,
        retryable=retryable,
        http_status=result.http_status,
    )


def dispatch_digest_deliveries(
    *,
    store: Any,
    repo_id: str,
    session_id: str,
    title: str,
    markdown_body: str,
    email_provider: EmailProvider | None = None,
    email_to: str = "",
    email_notifications_enabled: bool = False,
    digest_github_issue_enabled: bool = False,
    gh_write_factory: Any | None = None,
    permission_preflight: PermissionPreflightFn | None = None,
) -> dict[str, Any]:
    """Dispatch both optional digest channels independently without blocking callers."""
    gh_result = deliver_digest_github_issue(
        store=store,
        repo_id=repo_id,
        session_id=session_id,
        title=title,
        markdown_body=markdown_body,
        enabled=digest_github_issue_enabled,
        gh_write_factory=gh_write_factory,
        permission_preflight=permission_preflight,
    )
    if email_provider is not None:
        email_res = deliver_digest_email(
            store=store,
            email_provider=email_provider,
            repo_id=repo_id,
            session_id=session_id,
            to_address=email_to,
            subject=title,
            text_body=markdown_body,
            enabled=email_notifications_enabled,
        )
        email_dict: dict[str, Any] = {
            "status": email_res.status,
            "sent": email_res.sent,
            "provider": email_res.provider,
            "messageId": email_res.message_id,
            "error": email_res.error,
        }
    else:
        email_dict = {
            "status": "skipped_disabled" if not email_notifications_enabled else "permanent_failed",
            "sent": False,
            "provider": "noop",
            "error": None if not email_notifications_enabled else "email_provider_unavailable",
        }
    return {
        "githubIssue": gh_result,
        "email": email_dict,
    }
