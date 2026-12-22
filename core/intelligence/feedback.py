"""Maintainer Feedback Recording & Durable Advisory Suggestion Drafts (F23).

Records structured signals (approvals, vetoes, quarantine releases, label corrections) and
persists deterministic, explainable advisory configuration suggestions WITH an immutable
approval/rejection audit trail.

Security invariants:
  - ``policyMutationMode`` is always ``"advisory_only"``.
  - ``autoApplyAllowed`` is always ``False``.
  - Approving a suggestion records a human review artifact only; it NEVER modifies
    active policies or relaxes hard-floor safety rules.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from core.ids import new_ulid
from core.models import utc_now

DEFAULT_FEEDBACK_WINDOW = 200


def _signal_kind(event: dict[str, Any]) -> str:
    return str(event.get("signal_kind") or event.get("signalKind") or "other")


def _feedback_id(event: dict[str, Any]) -> str:
    return str(event.get("id") or event.get("SK") or "")


def generate_advisory_suggestions(
    events: list[dict[str, Any]],
    *,
    repo_id: str,
    threshold: int = 3,
) -> list[dict[str, Any]]:
    """Produce deduplicated advisory-only config suggestions from repeated signals."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        by_kind.setdefault(_signal_kind(ev), []).append(ev)

    suggestions: list[dict[str, Any]] = []
    now_iso = utc_now().isoformat()

    veto_events = by_kind.get("vetoed", [])
    if len(veto_events) >= threshold:
        source_ids = sorted(fid for fid in (_feedback_id(e) for e in veto_events) if fid)[:20]
        suggestions.append(
            {
                "id": f"suggest-veto-{repo_id}",
                "repoId": repo_id,
                "suggestionType": "veto_threshold_review",
                "signalKind": "vetoed",
                "count": len(veto_events),
                "policyRule": "merge_policy.require_explicit_approval",
                "recommendation": (
                    "Review PR risk thresholds: multiple recent proposals were vetoed."
                ),
                "reasoning": (
                    f"Observed {len(veto_events)} veto signals within the recent "
                    f"{len(events)}-event window (threshold={threshold})."
                ),
                "evidence": {
                    "signalCount": len(veto_events),
                    "threshold": threshold,
                    "windowSize": len(events),
                },
                "sourceFeedbackIds": source_ids,
                "policyMutationMode": "advisory_only",
                "autoApplyAllowed": False,
                "status": "draft",
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
        )

    quarantine_events = by_kind.get("quarantine_released", [])
    if len(quarantine_events) >= threshold:
        source_ids = sorted(fid for fid in (_feedback_id(e) for e in quarantine_events) if fid)[:20]
        suggestions.append(
            {
                "id": f"suggest-quarantine-{repo_id}",
                "repoId": repo_id,
                "suggestionType": "guardrail_fp_review",
                "signalKind": "quarantine_released",
                "count": len(quarantine_events),
                "policyRule": "guardrails.input.heuristics",
                "recommendation": (
                    "Review false-positive heuristic phrases; hard floors remain unchanged."
                ),
                "reasoning": (
                    f"Observed {len(quarantine_events)} quarantine_released signals within the "
                    f"recent {len(events)}-event window (threshold={threshold})."
                ),
                "evidence": {
                    "signalCount": len(quarantine_events),
                    "threshold": threshold,
                    "windowSize": len(events),
                },
                "sourceFeedbackIds": source_ids,
                "policyMutationMode": "advisory_only",
                "autoApplyAllowed": False,
                "status": "draft",
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
        )

    return suggestions


def reconcile_advisory_suggestions(
    store: Any,
    *,
    repo_id: str,
    feedback_window: list[dict[str, Any]],
    threshold: int = 3,
) -> list[dict[str, Any]]:
    """Persist newly triggered advisory suggestions without overwriting reviewed decisions."""
    pk = f"REPO#{repo_id}"
    drafts = generate_advisory_suggestions(feedback_window, repo_id=repo_id, threshold=threshold)
    persisted: list[dict[str, Any]] = []
    for draft in drafts:
        sk = f"INTEL#SUGGEST#{draft['id']}"
        record = {"PK": pk, "SK": sk, **draft}
        inserted = store.put_item(record, if_not_exists=True)
        if inserted:
            persisted.append(record)
        else:
            existing = store.get_item(pk, sk, consistent_read=True)
            if isinstance(existing, dict):
                persisted.append(existing)
    return persisted


def record_suggestion_decision(
    store: Any,
    *,
    repo_id: str,
    suggestion_id: str,
    decision: str,
    actor: str,
    note: str = "",
) -> dict[str, Any]:
    """Approve or reject an advisory suggestion without mutating active policy rules."""
    if decision not in {"approved", "rejected"}:
        raise ValueError(f"unsupported_suggestion_decision:{decision}")
    pk = f"REPO#{repo_id}"
    sk = f"INTEL#SUGGEST#{suggestion_id}"
    existing = store.get_item(pk, sk, consistent_read=True)
    if not isinstance(existing, dict):
        raise KeyError(f"suggestion_not_found:{suggestion_id}")
    if str(existing.get("repoId") or "") != str(repo_id):
        raise KeyError(f"suggestion_not_found:{suggestion_id}")

    now_iso = utc_now().isoformat()
    previous_status = str(existing.get("status") or "draft")
    updated = {
        **existing,
        "status": decision,
        "policyMutationMode": "advisory_only",
        "autoApplyAllowed": False,
        "reviewedBy": actor,
        "reviewedAt": now_iso,
        "reviewNote": (note or "")[:500],
        "updatedAt": now_iso,
    }
    store.put_item(updated)

    audit_id = new_ulid()
    audit_record = {
        "PK": pk,
        "SK": f"INTEL#SUGGEST_AUDIT#{suggestion_id}#{audit_id}",
        "auditId": audit_id,
        "suggestionId": suggestion_id,
        "repoId": repo_id,
        "previousStatus": previous_status,
        "decision": decision,
        "actor": actor,
        "note": (note or "")[:500],
        "policyMutationMode": "advisory_only",
        "autoApplyAllowed": False,
        "createdAt": now_iso,
    }
    store.put_item(audit_record, if_not_exists=True)
    return {"suggestion": updated, "audit": audit_record}


def summarize_feedback(
    events: list[dict[str, Any]],
    *,
    repo_id: str = "",
    suggestions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Summarize recorded maintainer feedback signals without mutating safety policies."""
    counts = Counter(_signal_kind(e) for e in events)
    resolved_suggestions = (
        suggestions
        if suggestions is not None
        else (generate_advisory_suggestions(events, repo_id=repo_id) if repo_id else [])
    )
    return {
        "totalSignals": len(events),
        "bySignalKind": dict(counts),
        "policyMutationMode": "advisory_only",
        "suggestions": resolved_suggestions,
        "recent": events[:20],
    }
