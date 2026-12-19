"""EventBridge Scheduler one-time timer handler (README §5.14)."""

from __future__ import annotations

from typing import Any


def route_timer_event(event: dict[str, Any]) -> dict[str, Any]:
    """Classify and validate incoming EventBridge Scheduler timer payloads."""
    timer_kind = str(event.get("kind") or "")
    repo_id = str(event.get("repo_id") or "")
    if timer_kind not in {"veto_expiry", "session_end", "watch_expiry"}:
        return {"ok": False, "reason": f"unknown_timer_kind:{timer_kind}"}
    if not repo_id:
        return {"ok": False, "reason": "missing_repo_id"}
    return {
        "ok": True,
        "kind": timer_kind,
        "repo_id": repo_id,
        "target": str(event.get("target") or ""),
        "job_id": str(event.get("job_id") or ""),
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point for EventBridge Scheduler one-time timers."""
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else event
    if not isinstance(detail, dict):
        return {"ok": False, "reason": "invalid_event"}
    return route_timer_event(detail)
