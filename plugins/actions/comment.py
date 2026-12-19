"""Protocol-compliant comment action plugin (README §5.7–§5.8, §6)."""

from __future__ import annotations

from typing import Any

from core.github_client import GitHubWriteClient
from core.models import ActionProposal, ActionResult, ItemContext
from plugins.output_guards.action_validator import ActionValidatorGuard
from plugins.output_guards.comment_filter import CommentFilterGuard, append_required_footer


def _parse_number(proposal: ActionProposal) -> int:
    raw = proposal.payload.get("number")
    if raw is not None:
        return int(raw)
    if "#" in proposal.target:
        return int(proposal.target.rsplit("#", 1)[1])
    raise ValueError(f"Cannot determine target item number from '{proposal.target}'")


class CommentAction:
    """Posts a validated comment through GitHubWriteClient after output guardrails."""

    name = "comment"
    kind = "comment"

    def __init__(self) -> None:
        self._action_validator = ActionValidatorGuard()

    def execute(self, proposal: ActionProposal, gh: GitHubWriteClient) -> ActionResult:
        if proposal.kind != "comment":
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule="comment_action.kind_mismatch",
                reason=f"CommentAction cannot execute '{proposal.kind}'",
            )

        repo_full_name = str(proposal.payload.get("repo_full_name") or "").strip()
        if not repo_full_name:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule="comment_action.missing_repo",
                reason="missing repo_full_name in proposal payload",
            )

        raw_ctx: Any = proposal.payload.get("ctx")
        if raw_ctx is None:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule="comment_action.missing_context",
                reason="missing ItemContext in proposal payload (fail closed)",
            )
        ctx = raw_ctx if isinstance(raw_ctx, ItemContext) else ItemContext.model_validate(raw_ctx)

        allowlist = list(proposal.payload.get("link_allowlist") or [])
        max_chars = int(proposal.payload.get("max_chars") or 4000)
        required_footer = bool(proposal.payload.get("required_footer", True))

        # Fail-closed output guardrails
        val_decision = self._action_validator.check(proposal, ctx)
        if not val_decision.allowed:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule=val_decision.rule,
                reason=val_decision.reason,
            )

        comment_filter = CommentFilterGuard(link_allowlist=allowlist, max_chars=max_chars)
        filt_decision = comment_filter.check(proposal, ctx)
        if not filt_decision.allowed:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule=filt_decision.rule,
                reason=filt_decision.reason,
            )

        try:
            number = _parse_number(proposal)
        except ValueError as exc:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="comment",
                target=proposal.target,
                rule="comment_action.invalid_target",
                reason=str(exc),
            )

        body = str(proposal.payload.get("body") or "")
        if required_footer:
            body = append_required_footer(body)

        resp = gh.post_comment(repo_full_name, number, body)
        return ActionResult(
            allowed=True,
            executed=True,
            kind="comment",
            target=proposal.target,
            rule="executed",
            reason="comment posted",
            external_id=str(resp.get("id", "")),
        )
