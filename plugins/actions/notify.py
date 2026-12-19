"""Protocol-compliant notification action plugin (README §5.7, §6, §16.1)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from core.models import ActionProposal, ActionResult

_SECRET_RE = re.compile(
    r"(AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


class NotifyAction:
    """Validates and dispatches maintainer notifications without leaking secrets."""

    name = "notify"
    kind = "notify"

    def __init__(self, notifier: Callable[[str, str, list[str]], None] | None = None) -> None:
        self._notifier = notifier

    def execute(self, proposal: ActionProposal, gh: Any) -> ActionResult:
        if proposal.kind != "notify":
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule="notify_action.kind_mismatch",
                reason=f"NotifyAction cannot execute '{proposal.kind}'",
            )

        subject = str(proposal.payload.get("subject") or "").strip()
        message = str(proposal.payload.get("message") or "").strip()
        if not subject or not message:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="notify",
                target=proposal.target,
                rule="notify_action.empty_content",
                reason="notification requires non-empty subject and message",
            )

        if _SECRET_RE.search(subject) or _SECRET_RE.search(message):
            return ActionResult(
                allowed=False,
                executed=False,
                kind="notify",
                target=proposal.target,
                rule="notify_action.secret_detected",
                reason="notification content contains potential credential pattern",
            )

        recipients = [
            str(r).strip().lower()
            for r in (proposal.payload.get("recipients") or [])
            if str(r).strip()
        ]
        allowlist = {
            str(a).strip().lower()
            for a in (proposal.payload.get("recipient_allowlist") or [])
            if str(a).strip()
        }
        if recipients and allowlist:
            unauthorized = [r for r in recipients if r not in allowlist]
            if unauthorized:
                return ActionResult(
                    allowed=False,
                    executed=False,
                    kind="notify",
                    target=proposal.target,
                    rule="notify_action.recipient_not_allowed",
                    reason=f"unauthorized recipients: {sorted(set(unauthorized))}",
                )

        if self._notifier is None:
            return ActionResult(
                allowed=True,
                executed=False,
                kind="notify",
                target=proposal.target,
                rule="notify_action.no_notifier",
                reason="validated notification but no notifier backend configured",
            )

        self._notifier(subject, message, recipients)
        return ActionResult(
            allowed=True,
            executed=True,
            kind="notify",
            target=proposal.target,
            rule="executed",
            reason="notification dispatched",
        )
