"""Deterministic action validator output guard (README §5.8)."""

from __future__ import annotations

from core.models import ActionProposal, Decision, ItemContext
from core.policy import latest_evidence


class ActionValidatorGuard:
    """Validates that proposed actions are permitted for the item's verdict and type."""

    name = "action_validator"

    def check(self, proposal: ActionProposal, ctx: ItemContext) -> Decision:
        if ctx.verdict == "blocked":
            if proposal.kind == "label":
                labels = set(proposal.payload.get("labels") or [])
                if labels <= {"rp:quarantined"}:
                    return Decision(
                        allowed=True,
                        rule="action_validator.quarantine_label",
                        reason="quarantine label allowed on blocked item",
                    )
            if proposal.kind == "notify":
                return Decision(
                    allowed=True,
                    rule="action_validator.quarantine_notify",
                    reason="maintainer escalation allowed on blocked item",
                )
            return Decision(
                allowed=False,
                rule="action_validator.blocked_verdict",
                reason=f"action '{proposal.kind}' disallowed for blocked item",
            )

        if ctx.verdict == "suspicious" and proposal.kind == "comment" and ctx.item_type == "issue":
            return Decision(
                allowed=False,
                rule="action_validator.suspicious_reply",
                reason="issue comment replies are disabled on suspicious items",
            )

        if proposal.kind == "merge":
            if not ctx.head_sha:
                return Decision(
                    allowed=False,
                    rule="action_validator.merge_no_sha",
                    reason="merge proposal missing head_sha",
                )
            ci_ev = latest_evidence(ctx.evidence, "ci", head_sha=ctx.head_sha)
            if ci_ev is None or ci_ev.status != "pass":
                return Decision(
                    allowed=False,
                    rule="action_validator.merge_ci_missing",
                    reason="merge proposal lacks passing CI evidence for current head_sha",
                )

        if proposal.kind == "revert":
            return Decision(
                allowed=False,
                rule="action_validator.revert_disabled",
                reason="automated revert action is deferred in MVP",
            )

        return Decision(allowed=True, rule="action_validator.ok", reason="action permitted")
