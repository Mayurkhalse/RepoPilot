"""Protocol-compliant label action plugin (README §5.7–§5.8, §6)."""

from __future__ import annotations

from typing import Any

from core.github_client import GitHubWriteClient
from core.models import ActionProposal, ActionResult, ItemContext
from plugins.output_guards.action_validator import ActionValidatorGuard

PERMITTED_LABELS = frozenset(
    {
        "bug",
        "enhancement",
        "question",
        "documentation",
        "needs-repro",
        "good-first-issue",
        "rp:quarantined",
        "rp:possible-duplicate",
        "rp:needs-human",
    }
)


def _parse_number(proposal: ActionProposal) -> int:
    raw = proposal.payload.get("number")
    if raw is not None:
        return int(raw)
    if "#" in proposal.target:
        return int(proposal.target.rsplit("#", 1)[1])
    raise ValueError(f"Cannot determine target item number from '{proposal.target}'")


class LabelAction:
    """Applies allowlisted labels through GitHubWriteClient after validation."""

    name = "label"
    kind = "label"

    def __init__(self) -> None:
        self._action_validator = ActionValidatorGuard()

    def execute(self, proposal: ActionProposal, gh: GitHubWriteClient) -> ActionResult:
        if proposal.kind != "label":
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule="label_action.kind_mismatch",
                reason=f"LabelAction cannot execute '{proposal.kind}'",
            )

        repo_full_name = str(proposal.payload.get("repo_full_name") or "").strip()
        if not repo_full_name:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="label_action.missing_repo",
                reason="missing repo_full_name in proposal payload",
            )

        raw_ctx: Any = proposal.payload.get("ctx")
        if raw_ctx is None:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="label_action.missing_context",
                reason="missing ItemContext in proposal payload (fail closed)",
            )
        ctx = raw_ctx if isinstance(raw_ctx, ItemContext) else ItemContext.model_validate(raw_ctx)

        val_decision = self._action_validator.check(proposal, ctx)
        if not val_decision.allowed:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule=val_decision.rule,
                reason=val_decision.reason,
            )

        requested = [
            str(lbl).strip() for lbl in (proposal.payload.get("labels") or []) if str(lbl).strip()
        ]
        if not requested:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="label_action.empty",
                reason="no labels requested",
            )

        disallowed = [lbl for lbl in requested if lbl not in PERMITTED_LABELS]
        if disallowed:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="label_action.disallowed_label",
                reason=f"labels not in allowlist: {sorted(set(disallowed))}",
            )

        try:
            number = _parse_number(proposal)
        except ValueError as exc:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="label",
                target=proposal.target,
                rule="label_action.invalid_target",
                reason=str(exc),
            )

        applied = gh.add_labels(repo_full_name, number, sorted(set(requested)))
        return ActionResult(
            allowed=True,
            executed=True,
            kind="label",
            target=proposal.target,
            rule="executed",
            reason=f"applied labels: {applied}",
        )
