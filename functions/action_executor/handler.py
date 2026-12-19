"""Action executor Lambda (README §5.7).

The single component authorised to apply comment and label proposals to GitHub
after output guardrails, rate limits, and audit logging.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from core.config import Config
from core.ddb import DynamoDBStore
from core.errors import RateLimitExceededError
from core.github_client import GitHubWriteClient
from core.models import ActionProposal, ActionResult, EventKind, ItemContext
from core.plugin_api import OutputGuard
from core.rate_limit import RateLimiter
from functions.event_processor.handler import log_activity
from plugins.actions.comment import CommentAction
from plugins.actions.label import LabelAction
from plugins.actions.notify import NotifyAction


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
        comment_proposal = proposal.model_copy(
            update={
                "payload": {
                    **proposal.payload,
                    "repo_full_name": repo_full_name,
                    "number": ctx.number,
                    "ctx": ctx,
                    "link_allowlist": config.guardrails.output.link_allowlist,
                    "max_chars": config.guardrails.output.max_comment_chars,
                    "required_footer": config.guardrails.output.required_footer,
                }
            }
        )
        res = CommentAction().execute(comment_proposal, gh_write)
        if res.executed:
            log_activity(
                store,
                session_id,
                EventKind.REPLY_POSTED,
                item_ref=proposal.target,
                summary="Posted automated comment",
                decision="allowed",
                reason="output_guards_passed",
            )
        else:
            log_activity(
                store,
                session_id,
                EventKind.REPLY_BLOCKED,
                item_ref=proposal.target,
                summary="Comment action rejected",
                decision="denied",
                reason=res.reason,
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
        label_proposal = proposal.model_copy(
            update={
                "payload": {
                    **proposal.payload,
                    "repo_full_name": repo_full_name,
                    "number": ctx.number,
                    "ctx": ctx,
                }
            }
        )
        res = LabelAction().execute(label_proposal, gh_write)
        if res.executed:
            log_activity(
                store,
                session_id,
                EventKind.LABEL_APPLIED,
                item_ref=proposal.target,
                summary=res.reason,
                decision="allowed",
                reason="output_guards_passed",
            )
        else:
            log_activity(
                store,
                session_id,
                EventKind.REPLY_BLOCKED,
                item_ref=proposal.target,
                summary="Label action rejected",
                decision="denied",
                reason=res.reason,
            )
        return res

    if proposal.kind == "notify":
        notify_adapter = (
            (lambda subj, msg, _recips: notifier(subj, msg)) if notifier is not None else None
        )
        return NotifyAction(notifier=notify_adapter).execute(proposal, gh_write)

    return ActionResult(
        allowed=False,
        executed=False,
        kind=proposal.kind,
        target=proposal.target,
        rule="unsupported_action",
        reason=f"action_executor does not execute '{proposal.kind}'",
    )


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point to validate, rate-limit, and execute an ActionProposal."""
    from core.config import Config, HolidayModeConfig, RuntimeSettings
    from core.ddb import BotoDynamoDBStore, verify_repo_installation_binding
    from core.errors import AuthorizationError, ExternalServiceError
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.ids import reset_correlation_id, set_correlation_id
    from core.logging import get_logger, log_event
    from core.secrets import get_secret_string
    from functions.event_processor.handler import get_active_incident_level
    from plugins.output_guards.action_validator import ActionValidatorGuard
    from plugins.output_guards.comment_filter import CommentFilterGuard

    logger = get_logger(__name__)
    correlation_id = str(event.get("correlation_id") or "")
    token_ctx = set_correlation_id(correlation_id)
    try:
        try:
            proposal = ActionProposal.model_validate(event["proposal"])
            ctx = ItemContext.model_validate(event["ctx"])
            repo_full_name = str(event["repo_full_name"])
            session_id = str(event["session_id"])
            installation_id = int(event["installation_id"])
            raw_cfg = event.get("config")
            config = (
                Config.model_validate(raw_cfg)
                if isinstance(raw_cfg, dict)
                else Config(holiday_mode=HolidayModeConfig(back_on=ctx.back_on or "TBD"))
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, 30, "Malformed action_executor event", error=str(exc))
            return {"ok": False, "error": "invalid_event"}

        settings = RuntimeSettings()
        if not settings.github_app_id:
            log_event(logger, 40, "Missing REPOPILOT_GITHUB_APP_ID configuration")
            return {"ok": False, "error": "server_misconfigured"}

        store = BotoDynamoDBStore(
            settings.ddb_table_name,
            region_name=settings.aws_region,
            endpoint_url=settings.aws_endpoint_url,
        )
        try:
            verify_repo_installation_binding(store, ctx.repo_id, installation_id)
        except AuthorizationError as exc:
            log_event(
                logger,
                30,
                "Rejected action_executor installation binding mismatch",
                repo_id=ctx.repo_id,
                error=str(exc),
            )
            return {"ok": False, "error": "installation_binding_invalid", "message": str(exc)}

        try:
            private_key_pem = get_secret_string(
                settings.github_app_key_secret_name,
                region_name=settings.aws_region,
                endpoint_url=settings.aws_endpoint_url,
            )
            install_token = mint_installation_token(
                settings.github_app_id,
                private_key_pem,
                installation_id,
                permissions={"issues": "write", "pull_requests": "write"},
            )
        except ExternalServiceError as exc:
            log_event(logger, 40, "Failed to obtain GitHub write token", error=str(exc))
            raise

        incident_level = get_active_incident_level(store, ctx.repo_id)
        out_guards: list[OutputGuard] = [
            CommentFilterGuard(
                link_allowlist=config.guardrails.output.link_allowlist,
                max_chars=config.guardrails.output.max_comment_chars,
            ),
            ActionValidatorGuard(),
        ]
        gh = GitHubRESTClient(install_token)
        try:
            result = execute_proposal(
                proposal,
                repo_full_name=repo_full_name,
                session_id=session_id,
                ctx=ctx,
                config=config,
                output_guards=out_guards,
                store=store,
                gh_write=gh,
                incident_level=incident_level,
            )
            return result.model_dump(mode="json")
        finally:
            gh.close()
    finally:
        reset_correlation_id(token_ctx)
