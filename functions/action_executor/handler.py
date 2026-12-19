"""Action executor Lambda (README §5.7).

The single component authorised to apply comment and label proposals to GitHub
after output guardrails, rate limits, and audit logging.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from core.config import Config
from core.ddb import DynamoDBStore
from core.errors import RateLimitExceededError
from core.github_client import GitHubWriteClient
from core.models import ActionProposal, ActionResult, EventKind, ItemContext
from core.plugin_api import OutputGuard
from core.rate_limit import RateLimiter
from functions.event_processor.handler import log_activity
from plugins.actions.executors import CommentAction, LabelAction
from plugins.output_guards.comment_filter import append_required_footer


def execute_proposal(
    proposal: ActionProposal,
    *,
    repo_full_name: str,
    session_id: str,
    ctx: ItemContext,
    config: Config,
    output_guards: Sequence[OutputGuard],
    store: DynamoDBStore,
    gh_write: GitHubWriteClient,
    incident_level: int = 0,
    notifier: Callable[[str, str], None] | None = None,
) -> ActionResult:
    """Validate, rate-limit, execute, and audit a single ActionProposal."""
    # Incident level >= 2 halts all writes
    if incident_level >= 2:
        reason = f"writes halted at incident level {incident_level}"
        log_activity(
            store,
            session_id,
            EventKind.REPLY_BLOCKED,
            item_ref=proposal.target,
            summary=f"Blocked {proposal.kind}",
            decision="denied",
            reason=reason,
        )
        return ActionResult(
            allowed=False,
            executed=False,
            kind=proposal.kind,
            target=proposal.target,
            rule="incident_halt",
            reason=reason,
        )

    # Run every output guardrail (fail closed)
    for guard in output_guards:
        try:
            decision = guard.check(proposal, ctx)
        except Exception as exc:  # noqa: BLE001 - fail closed
            reason = f"output guard exception: {type(exc).__name__}"
            log_activity(
                store,
                session_id,
                EventKind.REPLY_BLOCKED,
                item_ref=proposal.target,
                summary=f"Blocked {proposal.kind}",
                decision="denied",
                reason=reason,
            )
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule="output_guard_exception",
                reason=reason,
            )
        if not decision.allowed:
            log_activity(
                store,
                session_id,
                EventKind.REPLY_BLOCKED,
                item_ref=proposal.target,
                summary=f"Blocked {proposal.kind}",
                decision="denied",
                reason=decision.reason,
            )
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule=decision.rule,
                reason=decision.reason,
            )

    limiter = RateLimiter(store)
    if proposal.kind == "comment":
        try:
            limiter.check_and_increment(ctx.repo_id, "comment", config.limits.comments_per_hour)
        except RateLimitExceededError as exc:
            log_activity(
                store,
                session_id,
                EventKind.REPLY_BLOCKED,
                item_ref=proposal.target,
                summary="Comment rate limit reached",
                decision="denied",
                reason=str(exc),
            )
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule="rate_limit",
                reason=str(exc),
            )
        body = str(proposal.payload.get("body", ""))
        if config.guardrails.output.required_footer:
            body = append_required_footer(body)
        final_proposal = proposal.model_copy(update={"payload": {**proposal.payload, "body": body}})
        res = CommentAction().execute(repo_full_name, ctx.number, final_proposal, gh_write)
        log_activity(
            store,
            session_id,
            EventKind.REPLY_POSTED,
            item_ref=proposal.target,
            summary="Posted automated comment",
            decision="allowed",
            reason="output_guards_passed",
        )
        return res

    if proposal.kind == "label":
        try:
            limiter.check_and_increment(ctx.repo_id, "label", config.limits.labels_per_hour)
        except RateLimitExceededError as exc:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="rate_limit",
                reason=str(exc),
            )
        res = LabelAction().execute(repo_full_name, ctx.number, proposal, gh_write)
        log_activity(
            store,
            session_id,
            EventKind.LABEL_APPLIED,
            item_ref=proposal.target,
            summary=res.reason,
            decision="allowed",
            reason="output_guards_passed",
        )
        return res

    if proposal.kind == "notify":
        if notifier is not None:
            notifier(
                str(proposal.payload.get("subject", "RepoPilot Notification")),
                str(proposal.payload.get("message", "")),
            )
        return ActionResult(
            allowed=True,
            executed=notifier is not None,
            kind="notify",
            target=proposal.target,
            rule="notify",
            reason="notification dispatched" if notifier else "no notifier configured",
        )

    return ActionResult(
        allowed=False,
        executed=False,
        kind=proposal.kind,
        target=proposal.target,
        rule="unsupported_action",
        reason=f"action_executor does not execute '{proposal.kind}'",
    )
