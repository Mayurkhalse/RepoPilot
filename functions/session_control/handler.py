"""Holiday session control and slash command handler (README §5.16).

Authorisation is always verified via the GitHub collaborator permission API
(`write`, `maintain`, or `admin`), never from comment text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from core.config import Config
from core.ddb import (
    DynamoDBStore,
    ack_key,
    active_session_key,
    activity_key,
    item_key,
    session_key,
)
from core.errors import AuthorizationError
from core.github_client import GitHubReadClient
from core.ids import get_correlation_id, new_ulid
from core.models import EventKind, SessionRecord, utc_now
from core.pr_state import PRLifecycleState, transition
from core.s3 import ObjectStore

_WRITE_PERMISSIONS = frozenset({"admin", "maintain", "write"})
_HOLIDAY_ON_RE = re.compile(r"^/holiday\s+on(?:\s+until\s+(\d{4}-\d{2}-\d{2}))?\s*$", re.IGNORECASE)
_HOLIDAY_OFF_RE = re.compile(r"^/holiday\s+off\s*$", re.IGNORECASE)
_HOLIDAY_STATUS_RE = re.compile(r"^/holiday\s+status\s*$", re.IGNORECASE)
_VETO_RE = re.compile(r"^/veto\b", re.IGNORECASE)
_APPROVE_RE = re.compile(r"^/approve\b", re.IGNORECASE)
_RELEASE_RE = re.compile(r"^/release\b", re.IGNORECASE)


@dataclass(frozen=True)
class CommandResult:
    handled: bool
    command: str
    message: str
    session_id: str | None = None


def parse_slash_command(body: str) -> tuple[str, str | None] | None:
    """Parse supported maintainer slash commands from a comment body."""
    first_line = (body or "").strip().splitlines()[0].strip() if (body or "").strip() else ""
    if not first_line:
        return None
    if match := _HOLIDAY_ON_RE.match(first_line):
        return ("holiday_on", match.group(1))
    if _HOLIDAY_OFF_RE.match(first_line):
        return ("holiday_off", None)
    if _HOLIDAY_STATUS_RE.match(first_line):
        return ("holiday_status", None)
    if _VETO_RE.match(first_line):
        return ("veto", None)
    if _APPROVE_RE.match(first_line):
        return ("approve", None)
    if _RELEASE_RE.match(first_line):
        return ("release", None)
    return None


def _record_event(
    store: DynamoDBStore,
    session_id: str,
    kind: EventKind,
    *,
    actor: str,
    summary: str,
    item_ref: str = "",
    decision: str = "",
    reason: str = "",
) -> None:
    event_id = new_ulid()
    pk, sk = activity_key(session_id, event_id)
    store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "event_id": event_id,
            "session_id": session_id,
            "kind": kind.value,
            "item_ref": item_ref,
            "actor": actor,
            "summary": summary,
            "decision": decision,
            "reason": reason,
            "correlation_id": get_correlation_id(),
            "created_at": utc_now().isoformat(),
        }
    )


def handle_slash_command(
    *,
    repo_id: str,
    repo_full_name: str,
    sender_login: str,
    comment_body: str,
    item_number: int,
    item_type: str,
    head_sha: str | None,
    config: Config,
    store: DynamoDBStore,
    object_store: ObjectStore,
    gh_read: GitHubReadClient,
    digest_delivery_fn: Any | None = None,
) -> CommandResult:
    """Authorise and execute a RepoPilot slash command."""
    parsed = parse_slash_command(comment_body)
    if parsed is None:
        return CommandResult(handled=False, command="", message="No slash command detected")

    command, arg = parsed

    # Fail-closed permission check through GitHub API
    try:
        perm = gh_read.get_user_permission(repo_full_name, sender_login).lower()
    except Exception as exc:  # noqa: BLE001
        raise AuthorizationError(f"Unable to verify permission for {sender_login}: {exc}") from exc
    if perm not in _WRITE_PERMISSIONS:
        raise AuthorizationError(
            f"User '{sender_login}' lacks write permission ({perm}) to run /{command}"
        )

    active_pk, active_sk = active_session_key(repo_id)
    active = store.get_item(active_pk, active_sk, consistent_read=True)
    active_session_id = str(active["session_id"]) if active else None

    if command == "holiday_on":
        if active_session_id:
            return CommandResult(
                handled=True,
                command="holiday_on",
                session_id=active_session_id,
                message=f"Holiday mode is already active (session {active_session_id}).",
            )
        back_on = arg or config.holiday_mode.back_on
        session_id = new_ulid()
        config_s3_key = f"config-snapshots/{repo_id}/{session_id}.json"
        object_store.put_text(
            config_s3_key,
            config.model_dump_json(indent=2),
            content_type="application/json",
        )
        sess = SessionRecord(
            session_id=session_id,
            repo_id=repo_id,
            status="active",
            started_by=sender_login,
            back_on=back_on,
            config_s3_key=config_s3_key,
        )
        s_pk, s_sk = session_key(repo_id, session_id)
        store.put_item({"PK": s_pk, "SK": s_sk, **sess.model_dump(mode="json")})
        acquired = store.put_item(
            {"PK": active_pk, "SK": active_sk, "session_id": session_id},
            if_not_exists=True,
        )
        if not acquired:
            # Another concurrent /holiday on won the pointer; remove our unused session record.
            store.delete_item(s_pk, s_sk)
            winner = store.get_item(active_pk, active_sk, consistent_read=True)
            winner_id = str(winner["session_id"]) if winner and winner.get("session_id") else ""
            return CommandResult(
                handled=True,
                command="holiday_on",
                session_id=winner_id,
                message=(
                    f"Holiday mode is already active (session {winner_id})."
                    if winner_id
                    else "Holiday mode is already active."
                ),
            )
        _record_event(
            store,
            session_id,
            EventKind.SESSION_STARTED,
            actor=sender_login,
            summary=f"Holiday mode started until {back_on}",
        )
        return CommandResult(
            handled=True,
            command=command,
            message=f"Holiday mode started until {back_on}.",
            session_id=session_id,
        )

    if command == "holiday_off":
        if not active_session_id:
            return CommandResult(
                handled=True, command=command, message="No active holiday session."
            )
        s_pk, s_sk = session_key(repo_id, active_session_id)
        existing = store.get_item(s_pk, s_sk) or {}
        existing["status"] = "ended"
        existing["ended_at"] = utc_now().isoformat()
        store.put_item({"PK": s_pk, "SK": s_sk, **existing})
        store.delete_item(active_pk, active_sk)
        _record_event(
            store,
            active_session_id,
            EventKind.SESSION_ENDED,
            actor=sender_login,
            summary="Holiday mode ended by maintainer",
        )
        try:
            from functions.digest.handler import generate_and_archive_digest

            d_pk, d_sk = f"REPO#{repo_id}", f"DIGEST#{active_session_id}"
            claimed = store.put_item(
                {
                    "PK": d_pk,
                    "SK": d_sk,
                    "repo_id": repo_id,
                    "session_id": active_session_id,
                    "status": "generating",
                    "created_at": utc_now().isoformat(),
                },
                if_not_exists=True,
            )
            if claimed:
                try:
                    res = generate_and_archive_digest(
                        repo_full_name=repo_full_name,
                        repo_id=repo_id,
                        session_id=active_session_id,
                        date_label=utc_now().date().isoformat(),
                        store=store,
                        object_store=object_store,
                    )
                    store.put_item(
                        {
                            "PK": d_pk,
                            "SK": d_sk,
                            "repo_id": repo_id,
                            "session_id": active_session_id,
                            "status": "done",
                            "s3_key": res.s3_key,
                            "event_count": res.event_count,
                            "created_at": utc_now().isoformat(),
                        }
                    )
                    digest_md: str | None = res.markdown
                except Exception:
                    store.delete_item(d_pk, d_sk)
                    raise
            else:
                existing_d = store.get_item(d_pk, d_sk, consistent_read=True) or {}
                s3_key = str(existing_d.get("s3_key") or "")
                digest_md = (
                    object_store.get_text(s3_key)
                    if (s3_key and existing_d.get("status") == "done")
                    else None
                )
            if digest_delivery_fn is not None and digest_md:
                digest_delivery_fn(
                    repo_id=repo_id,
                    session_id=active_session_id,
                    title=f"Welcome-back digest — {utc_now().date().isoformat()}",
                    markdown_body=digest_md,
                )
        except Exception as exc:  # noqa: BLE001 - digest failure must not block ending session
            from core.logging import get_logger, log_event

            log_event(
                get_logger(__name__),
                30,
                "Digest generation failed after ending holiday session",
                repo_id=repo_id,
                session_id=active_session_id,
                error=type(exc).__name__,
            )
        return CommandResult(
            handled=True,
            command=command,
            message="Holiday mode ended.",
            session_id=active_session_id,
        )

    if command == "holiday_status":
        if not active_session_id:
            return CommandResult(
                handled=True, command=command, message="Holiday mode is currently inactive."
            )
        s_pk, s_sk = session_key(repo_id, active_session_id)
        sess_data: dict[str, Any] = store.get_item(s_pk, s_sk) or {}
        return CommandResult(
            handled=True,
            command=command,
            message=f"Holiday mode is active (back_on={sess_data.get('back_on', 'unknown')}).",
            session_id=active_session_id,
        )

    if not active_session_id:
        return CommandResult(
            handled=True,
            command=command,
            message="No active holiday session for this command.",
        )

    item_ref = f"{item_type}#{item_number}"
    now_iso = utc_now().isoformat()
    if command == "veto":
        if item_type != "pr":
            return CommandResult(
                handled=False,
                command=command,
                message=f"/veto is only valid on pull requests, not {item_type}#{item_number}.",
                session_id=active_session_id,
            )
        # 1. Persist idempotent active veto marker for this PR
        store.put_item(
            {
                "PK": f"ITEM#{repo_id}#PR#{item_number}",
                "SK": "VETO#ACTIVE",
                "vetoed_by": sender_login,
                "vetoed_at": now_iso,
                "head_sha": head_sha or "",
            }
        )
        # Check if a merge claim is already in flight or completed
        lock_item = store.get_item(
            f"ITEM#{repo_id}#PR#{item_number}", "MERGE#LOCK", consistent_read=True
        )
        in_flight_warning = ""
        if lock_item and lock_item.get("status") in {
            "merging",
            "merged",
            "uncertain_external_outcome",
        }:
            in_flight_warning = (
                f" WARNING: merge lock status is '{lock_item['status']}' — "
                "verify actual PR state on GitHub."
            )
        # 2. Mark all non-merged MERGEJOB records as vetoed
        jobs = store.query_prefix(f"ITEM#{repo_id}#PR#{item_number}", "MERGEJOB#")
        vetoed_count = 0
        for job_row in jobs:
            if job_row.get("status") in {"merged", "vetoed"}:
                continue
            updated = dict(job_row)
            updated["status"] = "vetoed"
            updated["vetoed_by"] = sender_login
            updated["vetoed_at"] = now_iso
            updated["reason"] = f"Vetoed by {sender_login}"
            store.put_item(updated)
            vetoed_count += 1
        # 3. Update item state to VETOED if tracked
        i_pk, i_sk = item_key(repo_id, item_type, item_number)
        existing_item = store.get_item(i_pk, i_sk)
        if existing_item:
            existing_item["state"] = PRLifecycleState.VETOED.value
            existing_item["vetoed_by"] = sender_login
            existing_item["vetoed_at"] = now_iso
            existing_item["updated_at"] = now_iso
            store.put_item(existing_item)
        _record_event(
            store,
            active_session_id,
            EventKind.VETOED,
            actor=sender_login,
            item_ref=item_ref,
            summary=(
                f"Maintainer vetoed merge for {item_ref} "
                f"({vetoed_count} job(s) updated).{in_flight_warning}"
            ),
            decision="vetoed",
        )
        _record_event(
            store,
            active_session_id,
            EventKind.FEEDBACK_MERGE_VETOED,
            actor=sender_login,
            item_ref=item_ref,
            summary=f"Feedback recorded: merge vetoed on {item_ref}",
        )
        return CommandResult(
            handled=True,
            command=command,
            message=f"Veto recorded for {item_ref}.{in_flight_warning}",
            session_id=active_session_id,
        )

    if command == "approve":
        if item_type != "pr" or item_number <= 0:
            return CommandResult(
                handled=False,
                command=command,
                message=f"/approve is only valid on pull requests, not {item_type}#{item_number}.",
                session_id=active_session_id,
            )
        try:
            pr = gh_read.get_pull_request(repo_full_name, item_number)
        except Exception as exc:  # noqa: BLE001 - fail closed if PR lookup fails
            return CommandResult(
                handled=False,
                command=command,
                message=f"Unable to fetch PR #{item_number} for approval ({type(exc).__name__}).",
                session_id=active_session_id,
            )
        if not isinstance(pr, dict) or int(pr.get("number") or 0) != item_number:
            return CommandResult(
                handled=False,
                command=command,
                message=f"PR identity verification failed for {item_ref}.",
                session_id=active_session_id,
            )
        live_sha = str((pr.get("head") or {}).get("sha") or "").strip()
        if not live_sha:
            return CommandResult(
                handled=False,
                command=command,
                message=f"Unable to determine current head SHA for {item_ref}.",
                session_id=active_session_id,
            )
        if head_sha and head_sha != live_sha:
            return CommandResult(
                handled=False,
                command=command,
                message=(
                    f"Stale approval rejected for {item_ref}: "
                    f"expected {head_sha[:8]} but current head is {live_sha[:8]}."
                ),
                session_id=active_session_id,
            )
        a_pk, a_sk = ack_key(repo_id, item_number, sender_login)
        now_ack = utc_now().isoformat()
        store.put_item(
            {
                "PK": a_pk,
                "SK": a_sk,
                "user": sender_login,
                "head_sha": live_sha,
                "at": now_ack,
                "approved_at": now_ack,
            }
        )
        _record_event(
            store,
            active_session_id,
            EventKind.VERIFICATION_FINISHED,
            actor=sender_login,
            item_ref=item_ref,
            summary=f"Maintainer approval recorded for {item_ref} at {live_sha[:8]}",
            decision="maintainer_ack",
        )
        return CommandResult(
            handled=True,
            command=command,
            message=f"Maintainer approval recorded for {item_ref} ({live_sha[:8]}).",
            session_id=active_session_id,
        )

    if command == "release":
        i_pk, i_sk = item_key(repo_id, item_type, item_number)
        existing_item = store.get_item(i_pk, i_sk)
        if (
            existing_item is None
            or existing_item.get("state") != PRLifecycleState.QUARANTINED.value
        ):
            return CommandResult(
                handled=True,
                command=command,
                message=f"Item {item_ref} is not currently quarantined; no state change made.",
                session_id=active_session_id,
            )
        next_state = transition(PRLifecycleState.QUARANTINED, PRLifecycleState.CLASSIFIED)
        existing_item["state"] = next_state.value
        existing_item["verdict"] = "suspicious"  # Must be re-evaluated before any privileged action
        existing_item["requires_rescreen"] = True
        existing_item["released_by"] = sender_login
        existing_item["released_at"] = now_iso
        existing_item["updated_at"] = now_iso
        existing_item["GSI1PK"] = f"REPO#{repo_id}#STATE#{next_state.value}"
        existing_item["GSI1SK"] = now_iso
        store.put_item(existing_item)
        _record_event(
            store,
            active_session_id,
            EventKind.FEEDBACK_QUARANTINE_RELEASED,
            actor=sender_login,
            item_ref=item_ref,
            summary=f"Maintainer released {item_ref} from quarantine for re-evaluation",
            decision="released_for_rescreen",
        )
        return CommandResult(
            handled=True,
            command=command,
            message=f"Released {item_ref} from quarantine for re-evaluation.",
            session_id=active_session_id,
        )

    return CommandResult(handled=False, command=command, message="Unsupported command")


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point for slash-command and control-plane session operations."""
    from core.config import Config, HolidayModeConfig, RuntimeSettings
    from core.ddb import BotoDynamoDBStore, verify_repo_installation_binding
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.s3 import BotoS3Store
    from core.secrets import get_secret_string

    required = ("repo_id", "repo_full_name", "sender_login", "comment_body", "installation_id")
    if any(not event.get(k) for k in required):
        return {"ok": False, "error": "missing_required_fields"}

    settings = RuntimeSettings()
    if not settings.github_app_id:
        return {"ok": False, "error": "server_misconfigured"}

    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    try:
        verify_repo_installation_binding(
            store, str(event["repo_id"]), int(event["installation_id"])
        )
    except AuthorizationError as exc:
        return {"ok": False, "error": "installation_binding_invalid", "message": str(exc)}

    private_key_pem = get_secret_string(
        settings.github_app_key_secret_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    token = mint_installation_token(
        settings.github_app_id,
        private_key_pem,
        int(event["installation_id"]),
        permissions={"metadata": "read", "pull_requests": "read"},
    )
    object_store = BotoS3Store(
        settings.s3_bucket_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    raw_cfg = event.get("config")
    config = (
        Config.model_validate(raw_cfg)
        if isinstance(raw_cfg, dict)
        else Config(holiday_mode=HolidayModeConfig(back_on=str(event.get("back_on") or "TBD")))
    )
    gh = GitHubRESTClient(token)
    try:
        res = handle_slash_command(
            repo_id=str(event["repo_id"]),
            repo_full_name=str(event["repo_full_name"]),
            sender_login=str(event["sender_login"]),
            comment_body=str(event["comment_body"]),
            item_number=int(event.get("item_number") or 0),
            item_type=str(event.get("item_type") or "issue"),
            head_sha=event.get("head_sha"),
            config=config,
            store=store,
            object_store=object_store,
            gh_read=gh,
        )
        return {
            "ok": True,
            "handled": res.handled,
            "command": res.command,
            "message": res.message,
            "session_id": res.session_id,
        }
    except AuthorizationError as exc:
        return {"ok": False, "error": "unauthorized", "message": str(exc)}
    finally:
        gh.close()
