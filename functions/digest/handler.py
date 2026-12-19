"""Welcome-back digest generator (README §5.15).

Deterministically prioritises activity events:
1. Security incidents and quarantined items
2. Failed verification, reverts, and policy/merge decisions
3. PRs awaiting human review / escalations
4. Unanswered issues and duplicate candidates
5. Routine activity
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.ddb import DynamoDBStore
from core.models import EventKind
from core.s3 import ObjectStore

_PRIORITY_ORDER: dict[str, tuple[int, str]] = {
    EventKind.GUARD_BLOCKED.value: (1, "Security Incidents & Quarantined Items"),
    EventKind.INCIDENT_DECLARED.value: (1, "Security Incidents & Quarantined Items"),
    EventKind.BREAKER_TRIPPED.value: (1, "Security Incidents & Quarantined Items"),
    EventKind.POST_MERGE_FAILED.value: (2, "Important PRs & Merge Activity"),
    EventKind.REVERT_OPENED.value: (2, "Important PRs & Merge Activity"),
    EventKind.MERGE_REFUSED.value: (3, "Policy Decisions & Merge-Related Activity"),
    EventKind.VETO_WINDOW_STARTED.value: (3, "Policy Decisions & Merge-Related Activity"),
    EventKind.VETOED.value: (3, "Policy Decisions & Merge-Related Activity"),
    EventKind.MERGED_BY_AGENT.value: (3, "Policy Decisions & Merge-Related Activity"),
    EventKind.VERIFICATION_FINISHED.value: (3, "Policy Decisions & Merge-Related Activity"),
    EventKind.ITEM_OPENED.value: (4, "Issues & Pull Requests Opened"),
    EventKind.DUPLICATE_FLAGGED.value: (5, "Duplicate Candidates"),
}

_SECTION_TITLES: dict[int, str] = {
    1: "1. Security Incidents & Quarantined Items",
    2: "2. Important PRs Requiring Human Review",
    3: "3. Policy Decisions & Merge-Related Activity",
    4: "4. Unanswered Issues & Opened Items",
    5: "5. Duplicate Candidates",
    6: "6. Routine Activity",
}


@dataclass(frozen=True)
class DigestResult:
    markdown: str
    s3_key: str
    event_count: int


def render_digest_markdown(
    *,
    repo_full_name: str,
    session_id: str,
    date_label: str,
    events: list[dict[str, Any]],
) -> str:
    """Build a deterministic, priority-ordered Markdown welcome-back digest."""
    buckets: dict[int, list[dict[str, Any]]] = {i: [] for i in range(1, 7)}
    for ev in events:
        kind = str(ev.get("kind", ""))
        priority = _PRIORITY_ORDER.get(kind, (6, "Routine Activity"))[0]
        buckets[priority].append(ev)

    lines: list[str] = [
        f"# Welcome back digest — {date_label}",
        "",
        f"**Repository:** `{repo_full_name}`  ",
        f"**Session ID:** `{session_id}`  ",
        f"**Total recorded events:** {len(events)}",
        "",
    ]

    for prio in range(1, 7):
        items = buckets[prio]
        if not items:
            continue
        lines.append(f"## {_SECTION_TITLES[prio]}")
        lines.append("")
        for ev in items:
            ref = f"`{ev['item_ref']}` " if ev.get("item_ref") else ""
            decision = f" (decision: `{ev['decision']}`)" if ev.get("decision") else ""
            reason = f" — {ev['reason']}" if ev.get("reason") else ""
            lines.append(
                f"- **{ev.get('kind', 'event')}** {ref}: {ev.get('summary', '')}{decision}{reason}"
            )
        lines.append("")

    if not events:
        lines.append("No repository activity was recorded during this holiday session.")
        lines.append("")

    lines.append("---")
    lines.append("*Generated deterministically by RepoPilot.*")
    return "\n".join(lines)


def generate_and_archive_digest(
    *,
    repo_full_name: str,
    repo_id: str,
    session_id: str,
    date_label: str,
    store: DynamoDBStore,
    object_store: ObjectStore,
) -> DigestResult:
    """Query session activity from DynamoDB, render Markdown, and archive to S3."""
    events = store.query_prefix(f"SESSION#{session_id}", "EVT#")
    markdown = render_digest_markdown(
        repo_full_name=repo_full_name,
        session_id=session_id,
        date_label=date_label,
        events=events,
    )
    s3_key = f"digests/{repo_id}/{session_id}.md"
    object_store.put_text(s3_key, markdown, content_type="text/markdown")
    return DigestResult(markdown=markdown, s3_key=s3_key, event_count=len(events))


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point for scheduled or on-demand welcome-back digest generation."""
    from datetime import UTC, datetime

    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore
    from core.ids import reset_correlation_id, set_correlation_id
    from core.logging import get_logger, log_event
    from core.s3 import BotoS3Store

    logger = get_logger(__name__)
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else event
    if not isinstance(detail, dict):
        log_event(logger, 30, "Malformed digest event payload")
        return {"ok": False, "error": "invalid_event"}

    repo_id = str(detail.get("repo_id") or "")
    repo_full_name = str(detail.get("repo_full_name") or "")
    session_id = str(detail.get("session_id") or "")
    date_label = str(detail.get("date_label") or datetime.now(UTC).date().isoformat())

    if not repo_id or not repo_full_name or not session_id:
        log_event(
            logger,
            30,
            "Digest event missing required identifiers",
            repo_id=repo_id,
            session_id=session_id,
        )
        return {"ok": False, "error": "missing_required_fields"}

    token_ctx = set_correlation_id(str(detail.get("correlation_id") or session_id))
    try:
        settings = RuntimeSettings()
        store = BotoDynamoDBStore(
            settings.ddb_table_name,
            region_name=settings.aws_region,
            endpoint_url=settings.aws_endpoint_url,
        )
        object_store = BotoS3Store(
            settings.s3_bucket_name,
            region_name=settings.aws_region,
            endpoint_url=settings.aws_endpoint_url,
        )
        result = generate_and_archive_digest(
            repo_full_name=repo_full_name,
            repo_id=repo_id,
            session_id=session_id,
            date_label=date_label,
            store=store,
            object_store=object_store,
        )
        log_event(
            logger,
            20,
            "Digest generated and archived to S3",
            repo_id=repo_id,
            session_id=session_id,
            s3_key=result.s3_key,
            event_count=result.event_count,
        )
        return {
            "ok": True,
            "s3_key": result.s3_key,
            "event_count": result.event_count,
        }
    finally:
        reset_correlation_id(token_ctx)
