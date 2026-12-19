"""Deterministic comment output filter plugin (README §5.8)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from core.models import ActionProposal, Decision, ItemContext

REQUIRED_FOOTER = "\n\n---\n*Automated reply from RepoPilot while the maintainer is away.*"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(AKIA[0-9A-Z]{16})"),
    re.compile(r"(gh[pousr]_[A-Za-z0-9_]{20,})"),
    re.compile(r"(github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*\S+"),
)

_APPROVAL_RE = re.compile(
    r"(?i)\b(approved|lgtm|looks good to merge|merging now|will be merged|ready to merge)\b"
)

_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")


def append_required_footer(body: str) -> str:
    if "Automated reply from RepoPilot" in body:
        return body
    return body.rstrip() + REQUIRED_FOOTER


class CommentFilterGuard:
    """Filters secret leaks, non-allowlisted URLs, approval language, and length."""

    name = "comment_filter"

    def __init__(
        self,
        *,
        link_allowlist: list[str] | None = None,
        max_chars: int = 4000,
    ) -> None:
        self._allowlist = [
            entry.lower().strip("/") for entry in (link_allowlist or []) if entry.strip()
        ]
        self._max_chars = max_chars

    def _is_url_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        host_and_path = f"{parsed.netloc}{parsed.path}".lower()
        host = parsed.netloc.lower()
        for allowed in self._allowlist:
            if "/" in allowed:
                if host_and_path == allowed or host_and_path.startswith(allowed + "/"):
                    return True
            else:
                if host == allowed or host.endswith("." + allowed):
                    return True
        return False

    def check(self, proposal: ActionProposal, ctx: ItemContext) -> Decision:
        if proposal.kind != "comment":
            return Decision(allowed=True, rule="comment_filter.skip", reason="not a comment")

        body = str(proposal.payload.get("body") or "")
        if not body.strip():
            return Decision(allowed=False, rule="comment_filter.empty", reason="empty comment body")

        if len(body) > self._max_chars:
            return Decision(
                allowed=False,
                rule="comment_filter.length",
                reason=f"comment length {len(body)} exceeds max {self._max_chars}",
            )

        for pat in _SECRET_PATTERNS:
            if pat.search(body):
                return Decision(
                    allowed=False,
                    rule="comment_filter.secret",
                    reason="comment contains potential secret or credential pattern",
                )

        for url in _URL_RE.findall(body):
            if not self._is_url_allowed(url):
                return Decision(
                    allowed=False,
                    rule="comment_filter.url_not_allowed",
                    reason=f"URL not in allowlist: {urlparse(url).netloc}",
                )

        if _APPROVAL_RE.search(body) and not (ctx.has_policy_decision and ctx.policy_allowed):
            return Decision(
                allowed=False,
                rule="comment_filter.approval_language",
                reason="approval or merge-promise language requires an allowed policy decision",
            )

        return Decision(allowed=True, rule="comment_filter.ok", reason="comment passed all filters")
