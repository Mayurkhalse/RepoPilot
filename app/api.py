"""Authenticated Dashboard REST API mounted under `/api`."""

from __future__ import annotations

import json
import re
import secrets
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError

from app.auth import (
    SESSION_COOKIE_NAME,
    build_github_authorize_url,
    exchange_github_oauth_code,
    get_auth_store,
    new_session,
    require_repo_access,
    require_user,
    verify_csrf,
)
from core.config import Config, HolidayModeConfig
from core.ddb import (
    ack_key,
    active_incident_key,
    active_session_key,
    breaker_key,
    session_key,
)
from core.ids import new_ulid
from core.models import EventKind, SessionRecord, utc_now
from core.pr_state import PRLifecycleState
from functions.digest.handler import generate_and_archive_digest
from functions.incident_manager.handler import set_incident_level

router = APIRouter(prefix="/api", tags=["dashboard"])

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_QUARANTINE_ID_RE = re.compile(r"^(issue|pr)#([1-9][0-9]*)$")


class SessionActionRequest(BaseModel):
    action: str = Field(pattern="^(start|stop|status)$")
    back_on: str | None = Field(default=None, max_length=32)


class QuarantineDecisionRequest(BaseModel):
    decision: str = Field(pattern="^(release|reject)$")
    note: str = Field(default="", max_length=500)


class ApprovalRequest(BaseModel):
    head_sha: str | None = Field(default=None, max_length=64)


class VetoRequest(BaseModel):
    reason: str = Field(default="Vetoed from dashboard", max_length=500)


class IncidentRequest(BaseModel):
    level: int = Field(ge=0, le=3)
    trigger: str = Field(default="dashboard_manual", min_length=1, max_length=200)


def _safe_redirect_path(raw: str | None) -> str:
    if (
        not raw
        or not raw.startswith("/")
        or raw.startswith("//")
        or "\\" in raw
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw)
    ):
        return "/"
    return raw


def _cookie_settings(request: Request) -> tuple[bool, Literal["lax", "strict", "none"]]:
    settings = request.app.state.settings
    raw_samesite = (getattr(settings, "cookie_samesite", "lax") or "lax").strip().lower()
    samesite: Literal["lax", "strict", "none"] = "lax"
    if raw_samesite == "strict":
        samesite = "strict"
    elif raw_samesite == "none":
        samesite = "none"
    secure = bool(
        settings.cookie_secure or settings.app_env.lower() == "production" or samesite == "none"
    )
    return secure, samesite


def _resolve_oauth_redirect_uri(request: Request) -> str:
    settings = request.app.state.settings
    configured = (settings.github_oauth_redirect_uri or "").strip()
    if configured:
        return configured
    if settings.app_env.lower() == "production":
        raise HTTPException(status_code=503, detail="oauth_redirect_uri_not_configured")
    return str(request.url_for("auth_callback"))


def _record_activity(
    store: Any,
    session_id: str,
    kind: EventKind,
    *,
    actor: str,
    summary: str,
    item_ref: str = "",
    decision: str = "",
    reason: str = "",
) -> None:
    if not session_id:
        return
    eid = new_ulid()
    store.put_item(
        {
            "PK": f"SESSION#{session_id}",
            "SK": f"EVT#{eid}",
            "event_id": eid,
            "session_id": session_id,
            "kind": kind.value,
            "item_ref": item_ref,
            "actor": actor,
            "summary": summary,
            "decision": decision,
            "reason": reason,
            "created_at": utc_now().isoformat(),
        }
    )


def _generate_digest_idempotent(
    *,
    store: Any,
    object_store: Any,
    repo_id: str,
    repo_full_name: str,
    session_id: str,
    date_label: str,
) -> dict[str, Any]:
    d_pk, d_sk = f"REPO#{repo_id}", f"DIGEST#{session_id}"
    now_iso = utc_now().isoformat()
    claimed = store.put_item(
        {
            "PK": d_pk,
            "SK": d_sk,
            "repo_id": repo_id,
            "session_id": session_id,
            "status": "generating",
            "created_at": now_iso,
        },
        if_not_exists=True,
    )
    if not claimed:
        existing = store.get_item(d_pk, d_sk, consistent_read=True) or {}
        if existing.get("status") == "generating":
            return {
                "sessionId": session_id,
                "s3Key": str(existing.get("s3_key") or ""),
                "eventCount": int(existing.get("event_count") or 0),
                "createdAt": str(existing.get("created_at") or ""),
                "status": "generating",
                "idempotentHit": True,
            }
        return {
            "sessionId": session_id,
            "s3Key": str(existing.get("s3_key") or ""),
            "eventCount": int(existing.get("event_count") or 0),
            "createdAt": str(existing.get("created_at") or ""),
            "status": str(existing.get("status") or "done"),
            "idempotentHit": True,
        }
    try:
        res = generate_and_archive_digest(
            repo_full_name=repo_full_name,
            repo_id=repo_id,
            session_id=session_id,
            date_label=date_label,
            store=store,
            object_store=object_store,
        )
        created_at = utc_now().isoformat()
        store.put_item(
            {
                "PK": d_pk,
                "SK": d_sk,
                "repo_id": repo_id,
                "session_id": session_id,
                "status": "done",
                "s3_key": res.s3_key,
                "event_count": res.event_count,
                "created_at": created_at,
            }
        )
        return {
            "sessionId": session_id,
            "s3Key": res.s3_key,
            "eventCount": res.event_count,
            "createdAt": created_at,
            "status": "done",
            "idempotentHit": False,
        }
    except Exception:
        store.delete_item(d_pk, d_sk)
        raise


def _load_repo_config(store: Any, object_store: Any, repo_id: str) -> Config:
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    if active and active.get("session_id"):
        sess = store.get_item(*session_key(repo_id, str(active["session_id"])))
        key = str((sess or {}).get("config_s3_key") or "")
        if key and object_store is not None:
            raw = object_store.get_text(key)
            if raw:
                return Config.model_validate_json(raw)
    saved = store.get_item(f"REPO#{repo_id}", "POLICY#CURRENT", consistent_read=True)
    if saved and isinstance(saved.get("config"), dict):
        return Config.model_validate(saved["config"])
    return Config(holiday_mode=HolidayModeConfig(back_on="TBD"))


def _queue_health_summary(pool: Any) -> dict[str, Any]:
    if pool is None:
        return {"available": False, "pending": 0, "running": 0, "done": 0, "dead": 0}
    counts = {"pending": 0, "running": 0, "done": 0, "dead": 0}
    try:
        with pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
            for status, cnt in cur.fetchall():
                if str(status) in counts:
                    counts[str(status)] = int(cnt)
    except Exception:  # noqa: BLE001 - report unavailable without leaking DSN/errors
        return {"available": False, "pending": 0, "running": 0, "done": 0, "dead": 0}
    return {"available": True, **counts}


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@router.get("/auth/login")
def auth_login(request: Request, next_path: str = Query(default="/", alias="next")) -> Any:
    settings = request.app.state.settings
    if not settings.github_oauth_client_id or not settings.github_oauth_client_secret:
        raise HTTPException(status_code=503, detail="github_oauth_not_configured")
    auth_store = get_auth_store(request)
    state = secrets.token_urlsafe(32)
    auth_store.create_oauth_state(state, _safe_redirect_path(next_path), 600)
    redirect_uri = _resolve_oauth_redirect_uri(request)
    url = build_github_authorize_url(
        client_id=settings.github_oauth_client_id,
        redirect_uri=redirect_uri,
        state=state,
    )
    return RedirectResponse(url=url, status_code=302)


@router.get("/auth/callback", name="auth_callback")
def auth_callback(request: Request, code: str = "", state: str = "") -> Any:
    settings = request.app.state.settings
    if not settings.github_oauth_client_id or not settings.github_oauth_client_secret:
        raise HTTPException(status_code=503, detail="github_oauth_not_configured")
    if not code or not state:
        raise HTTPException(status_code=400, detail="missing_oauth_code_or_state")
    auth_store = get_auth_store(request)
    redirect_after = auth_store.consume_oauth_state(state)
    if redirect_after is None:
        raise HTTPException(status_code=403, detail="invalid_or_expired_oauth_state")
    redirect_uri = _resolve_oauth_redirect_uri(request)
    exchange_fn = (
        getattr(request.app.state, "oauth_exchange_fn", None) or exchange_github_oauth_code
    )
    user_info, repo_perms = exchange_fn(
        client_id=settings.github_oauth_client_id,
        client_secret=settings.github_oauth_client_secret,
        code=code,
        redirect_uri=redirect_uri,
    )
    user_id = int(user_info.get("id") or 0)
    login = str(user_info.get("login") or "").strip()
    if user_id <= 0 or not login:
        raise HTTPException(status_code=401, detail="invalid_github_user_profile")
    session = new_session(
        github_user_id=user_id,
        github_login=login,
        avatar_url=str(user_info.get("avatar_url") or ""),
        repo_permissions=repo_perms,
        ttl_seconds=settings.dashboard_session_ttl_seconds,
    )
    auth_store.save_session(session)
    target = f"{settings.dashboard_origin.rstrip('/')}{_safe_redirect_path(redirect_after)}"
    secure, samesite = _cookie_settings(request)
    resp = RedirectResponse(url=target, status_code=302)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session.session_id,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=settings.dashboard_session_ttl_seconds,
        path="/",
    )
    return resp


@router.post("/auth/logout")
def auth_logout(request: Request) -> JSONResponse:
    session = require_user(request)
    verify_csrf(request, session)
    get_auth_store(request).delete_session(session.session_id)
    secure, samesite = _cookie_settings(request)
    resp = JSONResponse(status_code=200, content={"ok": True})
    resp.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure,
        samesite=samesite,
    )
    return resp


@router.get("/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    session = require_user(request)
    return {"user": session.public_profile()}


# ---------------------------------------------------------------------------
# Repository management
# ---------------------------------------------------------------------------
def _build_repo_summary(store: Any, repo_id: str, meta: dict[str, Any]) -> dict[str, Any]:
    full_name = str(meta.get("full_name") or "")
    owner, _, name = full_name.partition("/")
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    session_id = str(active["session_id"]) if active and active.get("session_id") else None
    back_on: str | None = None
    if session_id:
        sess = store.get_item(*session_key(repo_id, session_id))
        if sess:
            back_on = str(sess.get("back_on") or "TBD")
    inc = store.get_item(*active_incident_key(repo_id), consistent_read=True)
    incident_level = int((inc or {}).get("level") or 0)
    items = store.query_prefix(f"REPO#{repo_id}", "ITEM#")
    issues = [i for i in items if str(i.get("SK", "")).startswith("ITEM#issue#")]
    prs = [i for i in items if str(i.get("SK", "")).startswith("ITEM#pr#")]
    quarantined = [i for i in items if str(i.get("state") or "") == "QUARANTINED"]
    return {
        "repoId": str(repo_id),
        "owner": owner,
        "name": name or full_name,
        "fullName": full_name,
        "defaultBranch": str(meta.get("default_branch") or "main"),
        "installationId": int(meta.get("installation_id") or 0),
        "connectionStatus": "connected" if meta.get("status") == "active" else "unverified",
        "holidayModeActive": session_id is not None,
        "backOn": back_on,
        "incidentLevel": incident_level,
        "automationMode": "comment_only",
        "openIssuesCount": len(issues),
        "openPrsCount": len(prs),
        "pendingApprovalsCount": 0,
        "quarantinedCount": len(quarantined),
        "lastWebhookAt": str(meta.get("updated_at") or ""),
    }


@router.get("/repos")
def list_repos(request: Request) -> dict[str, Any]:
    session = require_user(request)
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="storage_unavailable")
    repos: list[dict[str, Any]] = []
    for repo_id in sorted(session.repo_permissions.keys()):
        if not session.can_read_repo(repo_id):
            continue
        meta = store.get_item(f"REPO#{repo_id}", "META", consistent_read=True)
        if meta is None:
            continue
        repos.append(_build_repo_summary(store, repo_id, meta))
    return {"repos": repos}


@router.get("/repos/{repo_id}")
def get_repo(request: Request, repo_id: str) -> dict[str, Any]:
    _, meta = require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    return {"repo": _build_repo_summary(store, repo_id, meta)}


@router.get("/repos/{repo_id}/status")
def get_repo_status(request: Request, repo_id: str) -> dict[str, Any]:
    _, meta = require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    worker = getattr(request.app.state, "worker", None)
    breaker = store.get_item(*breaker_key(repo_id), consistent_read=True)
    inc = store.get_item(*active_incident_key(repo_id), consistent_read=True)
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    return {
        "repoId": repo_id,
        "fullName": str(meta.get("full_name") or ""),
        "workerRunning": bool(worker and worker.is_running),
        "sessionActive": bool(active and active.get("session_id")),
        "incidentLevel": int((inc or {}).get("level") or 0),
        "breakerTripped": bool((breaker or {}).get("tripped")),
        "mergeExecutionEnabled": False,
        "queue": _queue_health_summary(getattr(request.app.state, "pool", None)),
    }


# ---------------------------------------------------------------------------
# Holiday sessions
# ---------------------------------------------------------------------------
@router.get("/repos/{repo_id}/session")
def get_repo_session(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    settings = request.app.state.settings
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    sid = str(active["session_id"]) if active and active.get("session_id") else None
    sess_row = store.get_item(*session_key(repo_id, sid)) if sid else None
    return {
        "session": {
            "repoId": repo_id,
            "sessionId": sid,
            "active": sid is not None,
            "startedBy": (sess_row or {}).get("started_by"),
            "startedAt": (sess_row or {}).get("started_at"),
            "backOn": (sess_row or {}).get("back_on"),
            "timezone": "UTC",
            "digestEmailEnabled": False,
            "digestIssueEnabled": False,
            "snsAlertsEnabled": False,
            "webhookSecretConfigured": bool(settings.github_webhook_secret),
            "githubAppKeyConfigured": bool(settings.github_app_private_key),
            "bedrockModelConfigured": bool(settings.gemini_chat_model),
            "embeddingModelConfigured": bool(settings.gemini_embedding_model),
        }
    }


@router.post("/repos/{repo_id}/session")
def mutate_repo_session(
    request: Request,
    repo_id: str,
    body: SessionActionRequest,
) -> dict[str, Any]:
    session, meta = require_repo_access(request, repo_id, min_role="admin")
    store = request.app.state.store
    object_store = getattr(request.app.state, "object_store", None)
    active_pk, active_sk = active_session_key(repo_id)
    active = store.get_item(active_pk, active_sk, consistent_read=True)
    active_sid = str(active["session_id"]) if active and active.get("session_id") else None

    if body.action == "status":
        return {"ok": True, "active": active_sid is not None, "sessionId": active_sid}

    if body.action == "start":
        if active_sid:
            return {"ok": True, "active": True, "sessionId": active_sid, "idempotent": True}
        cfg = _load_repo_config(store, object_store, repo_id)
        back_on = body.back_on or cfg.holiday_mode.back_on
        sid = new_ulid()
        s3_key = f"config-snapshots/{repo_id}/{sid}.json"
        if object_store is not None:
            object_store.put_text(
                s3_key, cfg.model_dump_json(indent=2), content_type="application/json"
            )
        rec = SessionRecord(
            session_id=sid,
            repo_id=repo_id,
            status="active",
            started_by=session.github_login,
            back_on=back_on,
            config_s3_key=s3_key,
        )
        s_pk, s_sk = session_key(repo_id, sid)
        store.put_item({"PK": s_pk, "SK": s_sk, **rec.model_dump(mode="json")})
        acquired = store.put_item(
            {"PK": active_pk, "SK": active_sk, "session_id": sid}, if_not_exists=True
        )
        if not acquired:
            store.delete_item(s_pk, s_sk)
            winner = store.get_item(active_pk, active_sk, consistent_read=True)
            wid = str((winner or {}).get("session_id") or "")
            return {"ok": True, "active": True, "sessionId": wid, "idempotent": True}
        _record_activity(
            store,
            sid,
            EventKind.SESSION_STARTED,
            actor=session.github_login,
            summary=f"Holiday mode started until {back_on}",
        )
        return {"ok": True, "active": True, "sessionId": sid, "backOn": back_on}

    # action == "stop"
    if not active_sid:
        return {"ok": True, "active": False, "sessionId": None, "idempotent": True}
    s_pk, s_sk = session_key(repo_id, active_sid)
    existing = store.get_item(s_pk, s_sk, consistent_read=True) or {}
    existing["status"] = "ended"
    existing["ended_at"] = utc_now().isoformat()
    store.put_item({"PK": s_pk, "SK": s_sk, **existing})
    store.delete_item(active_pk, active_sk)
    _record_activity(
        store,
        active_sid,
        EventKind.SESSION_ENDED,
        actor=session.github_login,
        summary="Holiday mode ended from dashboard",
    )
    digest_info: dict[str, Any] | None = None
    if object_store is not None:
        try:
            digest_info = _generate_digest_idempotent(
                store=store,
                object_store=object_store,
                repo_id=repo_id,
                repo_full_name=str(meta.get("full_name") or ""),
                session_id=active_sid,
                date_label=utc_now().date().isoformat(),
            )
        except Exception:  # noqa: BLE001 - digest failure must not block ending session
            digest_info = {"error": "digest_generation_failed"}
    return {"ok": True, "active": False, "sessionId": active_sid, "digest": digest_info}


# ---------------------------------------------------------------------------
# Activity, PRs, Issues
# ---------------------------------------------------------------------------
@router.get("/repos/{repo_id}/activity")
def get_repo_activity(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    event_kind: str = Query(default="", alias="kind"),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    sessions = store.query_prefix(f"REPO#{repo_id}", "SESSION#")
    all_events: list[dict[str, Any]] = []
    for srow in sessions:
        sid = str(srow.get("session_id") or "")
        if not sid:
            continue
        for ev in store.query_prefix(f"SESSION#{sid}", "EVT#"):
            if event_kind and str(ev.get("kind") or "") != event_kind:
                continue
            all_events.append(
                {
                    "id": str(ev.get("event_id") or ev.get("SK") or ""),
                    "repoId": repo_id,
                    "timestamp": str(ev.get("created_at") or ""),
                    "actor": str(ev.get("actor") or ""),
                    "eventType": str(ev.get("kind") or ""),
                    "outcome": str(ev.get("decision") or "info"),
                    "target": str(ev.get("item_ref") or ""),
                    "summary": str(ev.get("summary") or ""),
                    "details": str(ev.get("reason") or ""),
                    "correlationId": str(ev.get("correlation_id") or ""),
                }
            )
    all_events.sort(key=lambda e: e["timestamp"], reverse=True)
    page = all_events[offset : offset + limit]
    return {"events": page, "total": len(all_events), "limit": limit, "offset": offset}


def _normalize_verdict(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in {"clean", "suspicious", "blocked"}:
        return val
    return "suspicious"


def _normalize_ci_status(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in {"pass", "fail", "error", "skipped"}:
        return val
    return "skipped"


def _normalize_pr_state(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val == "merged":
        return "merged"
    if val in {"closed", "rejected"}:
        return "closed"
    return "open"


def _load_pr_detail(store: Any, repo_id: str, pr_number: int) -> dict[str, Any]:
    item = store.get_item(f"REPO#{repo_id}", f"ITEM#pr#{pr_number}")
    if item is None:
        raise HTTPException(status_code=404, detail="pull_request_not_found")
    verdicts = store.query_prefix(f"ITEM#{repo_id}#PR#{pr_number}", "VERDICT#")
    if not verdicts:
        verdicts = store.query_prefix(f"ITEM#{repo_id}#pr#{pr_number}", "VERDICT#")
    latest_verdict = max(verdicts, key=lambda r: str(r.get("SK") or ""), default=None)
    verifies = store.query_prefix(f"ITEM#{repo_id}#PR#{pr_number}", "VERIFY#ci#")
    latest_ci = max(verifies, key=lambda r: str(r.get("updated_at") or ""), default=None)
    acks = store.query_prefix(f"ITEM#{repo_id}#PR#{pr_number}", "ACK#", consistent_read=True)
    veto = store.get_item(f"ITEM#{repo_id}#PR#{pr_number}", "VETO#ACTIVE", consistent_read=True)
    updated_at = str(item.get("updated_at") or utc_now().isoformat())
    head_sha = str(item.get("head_sha") or (latest_verdict or {}).get("head_sha") or "")
    approvals = [
        {
            "user": a.get("user"),
            "headSha": a.get("head_sha"),
            "approvedAt": a.get("approved_at") or a.get("at"),
        }
        for a in acks
    ]
    vetoed = veto is not None
    verdict = _normalize_verdict((latest_verdict or {}).get("verdict") or item.get("verdict"))
    ci_status = _normalize_ci_status((latest_ci or {}).get("status"))
    risk_level = str(item.get("risk_level") or ("high" if verdict == "blocked" else "medium"))
    if risk_level not in {"low", "medium", "high"}:
        risk_level = "medium"
    return {
        "id": f"{repo_id}#pr#{pr_number}",
        "repoId": repo_id,
        "number": pr_number,
        "title": str(item.get("title") or f"Pull request #{pr_number}"),
        "body": str(item.get("body") or ""),
        "state": _normalize_pr_state(item.get("state")),
        "author": str(item.get("author") or "unknown"),
        "trustTier": str((latest_verdict or {}).get("trust_tier") or "new"),
        "sourceBranch": str(item.get("source_branch") or "feature"),
        "targetBranch": str(item.get("target_branch") or "main"),
        "headSha": head_sha,
        "baseSha": str(item.get("base_sha") or ""),
        "createdAt": str(item.get("created_at") or updated_at),
        "updatedAt": updated_at,
        "prType": str(item.get("pr_type") or "medium"),
        "sizeTier": str(item.get("size_tier") or "medium"),
        "riskLevel": risk_level,
        "guardVerdict": verdict,
        "ciStatus": ci_status,
        "reviewStatus": "approved" if approvals and not vetoed else "pending",
        "aiSummary": str(item.get("ai_summary") or "No AI summary recorded."),
        "aiRecommendedAction": str(item.get("ai_recommended_action") or "manual_review"),
        "riskFlags": list(item.get("risk_flags") or []),
        "protectedPathsTouched": list(item.get("protected_paths_touched") or []),
        "files": list(item.get("files") or []),
        "checks": list(item.get("checks") or []),
        "approvals": approvals,
        "vetoed": vetoed,
        "policyDecision": {
            "allowed": False,
            "rule": "vetoed" if vetoed else "merge_executor_disabled",
            "reason": (
                "Pull request is currently vetoed."
                if vetoed
                else "Automated merge execution is disabled in this deployment."
            ),
            "evaluatedAt": updated_at,
        },
        "executionHistory": list(item.get("execution_history") or []),
        "mergeEligible": False,
        "mergeExecutionEnabled": False,
    }


def _normalize_issue(repo_id: str, r: dict[str, Any]) -> dict[str, Any]:
    num = int(r.get("number") or 0)
    updated_at = str(r.get("updated_at") or utc_now().isoformat())
    raw_state = str(r.get("state") or "open").strip().lower()
    state = "closed" if raw_state == "closed" else "open"
    verdict = _normalize_verdict(r.get("verdict"))
    raw_prio = str(r.get("priority") or "medium").strip().lower()
    priority = raw_prio if raw_prio in {"low", "medium", "high"} else "medium"
    triage = "quarantined" if str(r.get("state") or "") == "QUARANTINED" else "triaged"
    return {
        "id": f"{repo_id}#issue#{num}",
        "repoId": repo_id,
        "number": num,
        "title": str(r.get("title") or f"Issue #{num}"),
        "body": str(r.get("body") or ""),
        "state": state,
        "author": str(r.get("author") or "unknown"),
        "trustTier": str(r.get("trust_tier") or "new"),
        "createdAt": str(r.get("created_at") or updated_at),
        "updatedAt": updated_at,
        "labels": list(r.get("labels") or []),
        "assignees": list(r.get("assignees") or []),
        "aiClassification": str(r.get("classification") or "unclassified"),
        "priority": priority,
        "triageStatus": triage,
        "guardVerdict": verdict,
        "suggestedReply": r.get("suggested_reply"),
        "citedPaths": list(r.get("cited_paths") or []),
        "policyDecision": {
            "allowed": verdict == "clean",
            "rule": "guard_verdict",
            "reason": f"Guard verdict is '{verdict}'.",
            "evaluatedAt": updated_at,
        },
        "comments": list(r.get("comments") or []),
        "actionHistory": list(r.get("action_history") or []),
    }


def _normalize_quarantine_item(repo_id: str, r: dict[str, Any]) -> dict[str, Any]:
    sk = str(r.get("SK") or "")
    item_id = sk.removeprefix("ITEM#")
    parts = item_id.split("#", 1)
    item_type = parts[0] if parts and parts[0] in {"issue", "pr"} else "issue"
    num = int(r.get("number") or (parts[1] if len(parts) > 1 and parts[1].isdigit() else 0))
    raw_state = str(r.get("state") or "QUARANTINED").upper()
    status_map = {
        "QUARANTINED": "pending",
        "RELEASED": "approved",
        "REJECTED": "rejected",
    }
    created_at = str(r.get("updated_at") or r.get("created_at") or utc_now().isoformat())
    verdict = str(r.get("verdict") or "suspicious").lower()
    allows_override = verdict != "blocked"
    return {
        "id": item_id,
        "repoId": repo_id,
        "target": f"{item_type}#{num}",
        "itemType": item_type,
        "itemNumber": num,
        "proposedAction": "comment",
        "actionSummary": str(r.get("title") or f"Quarantined {item_type}#{num}"),
        "proposedPayload": str(r.get("body") or ""),
        "reason": str(r.get("quarantine_reason") or f"Held by guard verdict ({verdict})"),
        "riskFlags": list(r.get("risk_flags") or [verdict]),
        "policyRule": str(r.get("policy_rule") or "guard_quarantine"),
        "createdAt": created_at,
        "status": "hard_blocked" if not allows_override else status_map.get(raw_state, "pending"),
        "allowsHumanApproval": allows_override,
        "evidenceSummary": list(r.get("evidence_summary") or []),
        "decidedBy": r.get("decided_by"),
        "decidedAt": r.get("decided_at"),
        "decisionNote": r.get("decision_note"),
    }


@router.get("/repos/{repo_id}/pull-requests")
def list_pull_requests(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows = store.query_prefix(f"REPO#{repo_id}", "ITEM#pr#")
    valid = [row for row in rows if int(row.get("number") or 0) > 0]
    total = len(valid)
    prs = [
        _load_pr_detail(store, repo_id, int(row["number"]))
        for row in valid[offset : offset + limit]
    ]
    return {"pullRequests": prs, "total": total, "limit": limit, "offset": offset}


@router.get("/repos/{repo_id}/pull-requests/{pr_number}")
def get_pull_request(request: Request, repo_id: str, pr_number: int) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    return {"pullRequest": _load_pr_detail(request.app.state.store, repo_id, pr_number)}


@router.get("/repos/{repo_id}/issues")
def list_issues(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows = store.query_prefix(f"REPO#{repo_id}", "ITEM#issue#")
    total = len(rows)
    issues = [_normalize_issue(repo_id, r) for r in rows[offset : offset + limit]]
    return {"issues": issues, "total": total, "limit": limit, "offset": offset}


@router.get("/repos/{repo_id}/issues/{issue_number}")
def get_issue(request: Request, repo_id: str, issue_number: int) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    row = store.get_item(f"REPO#{repo_id}", f"ITEM#issue#{issue_number}")
    if row is None:
        raise HTTPException(status_code=404, detail="issue_not_found")
    return {"issue": _normalize_issue(repo_id, row)}


# ---------------------------------------------------------------------------
# Quarantine, Policy, Digests, Approvals/Vetoes, Incidents
# ---------------------------------------------------------------------------
@router.get("/repos/{repo_id}/quarantine")
def list_quarantine(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows = store.query_prefix(f"REPO#{repo_id}", "ITEM#")
    quarantined = [r for r in rows if str(r.get("state") or "") == "QUARANTINED"]
    total = len(quarantined)
    items = [_normalize_quarantine_item(repo_id, r) for r in quarantined[offset : offset + limit]]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/repos/{repo_id}/quarantine/{item_id}/decision")
def decide_quarantine(
    request: Request,
    repo_id: str,
    item_id: str,
    body: QuarantineDecisionRequest,
) -> dict[str, Any]:
    if not _QUARANTINE_ID_RE.match(item_id):
        raise HTTPException(status_code=400, detail="invalid_quarantine_item_id")
    required_role = "admin" if body.decision == "release" else "write"
    session, _ = require_repo_access(request, repo_id, min_role=required_role)
    store = request.app.state.store
    row = store.get_item(f"REPO#{repo_id}", f"ITEM#{item_id}", consistent_read=True)
    if row is None:
        raise HTTPException(status_code=404, detail="quarantine_item_not_found")
    if str(row.get("state") or "") != "QUARANTINED":
        raise HTTPException(status_code=409, detail="item_not_quarantined")
    now_iso = utc_now().isoformat()
    if body.decision == "release":
        if str(row.get("verdict") or "").lower() == "blocked":
            raise HTTPException(status_code=403, detail="hard_blocked_item_cannot_be_released")
        row["state"] = "RELEASED"
        row["verdict"] = "suspicious"
        row["requires_rescreen"] = True
        row["GSI1PK"] = f"REPO#{repo_id}#STATE#CLASSIFIED"
        row["GSI1SK"] = now_iso
    else:
        row["state"] = "REJECTED"
    row["decided_by"] = session.github_login
    row["decided_at"] = now_iso
    row["updated_at"] = now_iso
    row["decision_note"] = body.note
    store.put_item(row)
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    if active and active.get("session_id"):
        _record_activity(
            store,
            str(active["session_id"]),
            EventKind.FEEDBACK_QUARANTINE_RELEASED,
            actor=session.github_login,
            item_ref=item_id,
            summary=f"Maintainer {body.decision}d quarantined item {item_id}",
            decision="released_for_rescreen" if body.decision == "release" else "rejected",
            reason=body.note,
        )
    return {
        "ok": True,
        "itemId": item_id,
        "state": row["state"],
        "requiresRescreen": bool(row.get("requires_rescreen")),
    }


@router.get("/repos/{repo_id}/policy")
def get_policy(request: Request, repo_id: str) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    saved = store.get_item(f"REPO#{repo_id}", "POLICY#CURRENT", consistent_read=True)
    if saved and isinstance(saved.get("config"), dict):
        cfg = Config.model_validate(saved["config"])
    else:
        cfg = _load_repo_config(store, getattr(request.app.state, "object_store", None), repo_id)
    return {"policy": json.loads(cfg.model_dump_json())}


@router.put("/repos/{repo_id}/policy")
def update_policy(request: Request, repo_id: str, body: dict[str, Any]) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="admin")
    store = request.app.state.store
    object_store = getattr(request.app.state, "object_store", None)
    try:
        validated = Config.model_validate(body)
    except ValidationError as exc:
        safe_errors = [
            {"field": ".".join(str(p) for p in err.get("loc", ())), "message": str(err.get("msg"))}
            for err in exc.errors()
        ]
        raise HTTPException(
            status_code=422, detail={"error": "invalid_policy_config", "fields": safe_errors}
        ) from exc
    store.put_item(
        {
            "PK": f"REPO#{repo_id}",
            "SK": "POLICY#CURRENT",
            "config": json.loads(validated.model_dump_json()),
            "updated_by": session.github_login,
            "updated_at": utc_now().isoformat(),
        }
    )
    if object_store is not None:
        object_store.put_text(
            f"config-snapshots/{repo_id}/latest.json",
            validated.model_dump_json(indent=2),
            content_type="application/json",
        )
    return {"ok": True, "policy": json.loads(validated.model_dump_json())}


@router.get("/repos/{repo_id}/digests")
def list_digests(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    rows = store.query_prefix(f"REPO#{repo_id}", "DIGEST#")
    total = len(rows)
    return {
        "digests": rows[offset : offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/repos/{repo_id}/digests/{session_id}")
def generate_digest(request: Request, repo_id: str, session_id: str) -> dict[str, Any]:
    _, meta = require_repo_access(request, repo_id, min_role="admin")
    store = request.app.state.store
    object_store = getattr(request.app.state, "object_store", None)
    if object_store is None:
        raise HTTPException(status_code=503, detail="object_store_unavailable")
    if store.get_item(*session_key(repo_id, session_id), consistent_read=True) is None:
        raise HTTPException(status_code=404, detail="session_not_found")
    digest = _generate_digest_idempotent(
        store=store,
        object_store=object_store,
        repo_id=repo_id,
        repo_full_name=str(meta.get("full_name") or ""),
        session_id=session_id,
        date_label=utc_now().date().isoformat(),
    )
    return {"ok": True, "digest": digest}


@router.post("/repos/{repo_id}/prs/{pr_number}/approve")
def approve_pr(
    request: Request,
    repo_id: str,
    pr_number: int,
    body: ApprovalRequest,
) -> dict[str, Any]:
    # Never accept approver identity from request body — strictly from verified server session.
    session, meta = require_repo_access(request, repo_id, write=True)
    if pr_number <= 0:
        raise HTTPException(status_code=400, detail="invalid_pr_number")
    store = request.app.state.store
    item = store.get_item(f"REPO#{repo_id}", f"ITEM#pr#{pr_number}", consistent_read=True)
    pr_lookup_fn = getattr(request.app.state, "pr_lookup_fn", None)
    live_sha = ""
    if pr_lookup_fn is not None:
        try:
            pr_data = pr_lookup_fn(
                full_name=str(meta.get("full_name") or ""),
                installation_id=int(meta.get("installation_id") or 0),
                pr_number=pr_number,
            )
        except Exception as exc:  # noqa: BLE001 - fail closed if live PR lookup fails
            raise HTTPException(status_code=502, detail="github_pr_lookup_failed") from exc
        if not isinstance(pr_data, dict) or int(pr_data.get("number") or 0) != pr_number:
            raise HTTPException(status_code=404, detail="pull_request_not_found")
        if str(pr_data.get("state") or "open").lower() != "open":
            raise HTTPException(status_code=409, detail="pull_request_not_open")
        live_sha = str((pr_data.get("head") or {}).get("sha") or "").strip()
    elif item is None:
        raise HTTPException(status_code=404, detail="pull_request_not_found")
    else:
        live_sha = str(item.get("head_sha") or "").strip()

    if not _HEX_SHA_RE.match(live_sha):
        raise HTTPException(status_code=409, detail="pr_head_sha_unavailable")

    requested_sha = (body.head_sha or "").strip()
    if requested_sha:
        if not _HEX_SHA_RE.match(requested_sha):
            raise HTTPException(status_code=400, detail="invalid_head_sha_format")
        if requested_sha.lower() != live_sha.lower():
            raise HTTPException(status_code=409, detail="stale_pr_head_sha")

    now_iso = utc_now().isoformat()
    a_pk, a_sk = ack_key(repo_id, pr_number, session.github_login)
    store.put_item(
        {
            "PK": a_pk,
            "SK": a_sk,
            "user": session.github_login,
            "head_sha": live_sha,
            "approved_at": now_iso,
            "at": now_iso,
            "source": "dashboard",
        }
    )
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    if active and active.get("session_id"):
        _record_activity(
            store,
            str(active["session_id"]),
            EventKind.VERIFICATION_FINISHED,
            actor=session.github_login,
            item_ref=f"pr#{pr_number}",
            summary=f"Maintainer approval recorded for pr#{pr_number} at {live_sha[:8]}",
            decision="maintainer_ack",
        )
    return {
        "ok": True,
        "repoId": repo_id,
        "prNumber": pr_number,
        "user": session.github_login,
        "headSha": live_sha,
        "merged": False,
    }


@router.post("/repos/{repo_id}/prs/{pr_number}/veto")
def veto_pr(
    request: Request,
    repo_id: str,
    pr_number: int,
    body: VetoRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, write=True)
    if pr_number <= 0:
        raise HTTPException(status_code=400, detail="invalid_pr_number")
    store = request.app.state.store
    item = store.get_item(f"REPO#{repo_id}", f"ITEM#pr#{pr_number}", consistent_read=True)
    if item is None:
        raise HTTPException(status_code=404, detail="pull_request_not_found")
    now_iso = utc_now().isoformat()
    store.put_item(
        {
            "PK": f"ITEM#{repo_id}#PR#{pr_number}",
            "SK": "VETO#ACTIVE",
            "vetoed_by": session.github_login,
            "reason": body.reason,
            "vetoed_at": now_iso,
            "head_sha": str(item.get("head_sha") or ""),
        }
    )
    lock_item = store.get_item(f"ITEM#{repo_id}#PR#{pr_number}", "MERGE#LOCK", consistent_read=True)
    in_flight_warning = ""
    if lock_item and lock_item.get("status") in {
        "merging",
        "merged",
        "uncertain_external_outcome",
    }:
        in_flight_warning = f"merge lock status is '{lock_item['status']}'"
    jobs = store.query_prefix(f"ITEM#{repo_id}#PR#{pr_number}", "MERGEJOB#")
    vetoed_jobs = 0
    for job_row in jobs:
        if job_row.get("status") in {"merged", "vetoed"}:
            continue
        updated = dict(job_row)
        updated["status"] = "vetoed"
        updated["vetoed_by"] = session.github_login
        updated["vetoed_at"] = now_iso
        updated["reason"] = body.reason
        store.put_item(updated)
        vetoed_jobs += 1
    item["state"] = PRLifecycleState.VETOED.value
    item["vetoed_by"] = session.github_login
    item["vetoed_at"] = now_iso
    item["updated_at"] = now_iso
    store.put_item(item)
    active = store.get_item(*active_session_key(repo_id), consistent_read=True)
    if active and active.get("session_id"):
        sid = str(active["session_id"])
        _record_activity(
            store,
            sid,
            EventKind.VETOED,
            actor=session.github_login,
            item_ref=f"pr#{pr_number}",
            summary=f"Maintainer vetoed merge for pr#{pr_number} ({vetoed_jobs} job(s) updated)",
            decision="vetoed",
            reason=body.reason,
        )
        _record_activity(
            store,
            sid,
            EventKind.FEEDBACK_MERGE_VETOED,
            actor=session.github_login,
            item_ref=f"pr#{pr_number}",
            summary=f"Feedback recorded: merge vetoed on pr#{pr_number}",
        )
    return {
        "ok": True,
        "repoId": repo_id,
        "prNumber": pr_number,
        "vetoedBy": session.github_login,
        "vetoedJobs": vetoed_jobs,
        "inFlightWarning": in_flight_warning or None,
    }


@router.get("/repos/{repo_id}/incidents")
def list_incidents(
    request: Request,
    repo_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_repo_access(request, repo_id, write=False)
    store = request.app.state.store
    active = store.get_item(*active_incident_key(repo_id), consistent_read=True)
    history = [
        h
        for h in store.query_prefix(f"REPO#{repo_id}", "INCIDENT#")
        if str(h.get("SK") or "") != "INCIDENT#ACTIVE"
    ]
    total = len(history)
    return {
        "active": active,
        "history": history[offset : offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/repos/{repo_id}/incidents")
def declare_incident(
    request: Request,
    repo_id: str,
    body: IncidentRequest,
) -> dict[str, Any]:
    session, _ = require_repo_access(request, repo_id, min_role="write")
    store = request.app.state.store
    current_inc = store.get_item(*active_incident_key(repo_id), consistent_read=True)
    current_level = int((current_inc or {}).get("level") or 0)
    if (body.level == 0 or body.level < current_level) and not session.can_admin_repo(repo_id):
        raise HTTPException(status_code=403, detail="repository_access_denied")
    rec = set_incident_level(
        store,
        repo_id=repo_id,
        level=body.level,
        trigger=f"{body.trigger} (by {session.github_login})",
    )
    return {"ok": True, "incidentId": rec.incident_id, "level": rec.level}
