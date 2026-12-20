"""Deterministic comment output filter plugin (README §5.8)."""

from __future__ import annotations

import html
import posixpath
import re
import unicodedata
from urllib.parse import unquote, urlparse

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

_APPROVAL_PUNCT_RE = re.compile(
    r"(?i)\b("
    r"l[\s.\-_]*g[\s.\-_]*t[\s.\-_]*m|"
    r"a[\s.\-_]*p[\s.\-_]*p[\s.\-_]*r[\s.\-_]*o[\s.\-_]*v[\s.\-_]*e[\s.\-_]*d|"
    r"ready[\s.\-_]+to[\s.\-_]+merge|"
    r"looks[\s.\-_]+good[\s.\-_]+to[\s.\-_]+merge|"
    r"merging[\s.\-_]+now|"
    r"will[\s.\-_]+be[\s.\-_]+merged"
    r")\b"
)

_INVISIBLE_SCAN_RE = re.compile(
    r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff\U000e0000-\U000e007f]"
)

_URL_RE = re.compile(
    r"(?:https?|ftp|file|javascript|data|vbscript)://[^\s\)\]>\"']+"
    r"|(?<![A-Za-z0-9:/])//[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s\)\]>\"']*)?"
    r"|\b(?:javascript|data|vbscript):[^\s\)\]>\"']+",
    re.IGNORECASE,
)


_INLINE_MD_MARKERS_RE = re.compile(r"[`*_~]+")


def _normalize_for_scan(text: str) -> str:
    """Build a dedicated security-scanning representation without mutating published output."""
    normalized = html.unescape(text)
    normalized = unicodedata.normalize("NFKC", normalized)
    normalized = _INVISIBLE_SCAN_RE.sub("", normalized)
    normalized = "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")
    normalized = _INLINE_MD_MARKERS_RE.sub("", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _canonical_repo_path(raw: str) -> str | None:
    """Canonicalize a repository-relative file path preserving case sensitivity.

    Returns None for invalid, absolute, directory, null-byte, or traversal paths.
    """
    if not raw or not isinstance(raw, str):
        return None
    decoded = unquote(unicodedata.normalize("NFKC", raw)).strip()
    if not decoded or "\x00" in decoded:
        return None
    decoded = decoded.replace("\\", "/")
    if decoded.startswith("/") or decoded.endswith("/") or re.match(r"^[A-Za-z]:", decoded):
        return None
    collapsed = re.sub(r"/{2,}", "/", decoded)
    norm = posixpath.normpath(collapsed)
    if norm in {"", ".", ".."} or norm.startswith("../") or norm.startswith("/"):
        return None
    return norm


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
        cleaned = url.strip()
        if cleaned.startswith("//"):
            return False
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if scheme not in {"https", "http"}:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        if port is not None and not (
            (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
        ):
            return False
        raw_host = (parsed.hostname or "").lower().rstrip(".")
        if not raw_host:
            return False
        try:
            host = raw_host.encode("idna").decode("ascii")
        except UnicodeError:
            return False
        host_and_path = f"{host}{parsed.path}".lower()
        for allowed in self._allowlist:
            allowed_norm = allowed.lower().strip("/")
            if not allowed_norm:
                continue
            if "/" in allowed_norm:
                allowed_host, allowed_rest = allowed_norm.split("/", 1)
                allowed_host = allowed_host.rstrip(".")
                if host == allowed_host and (
                    host_and_path == f"{allowed_host}/{allowed_rest}"
                    or host_and_path.startswith(f"{allowed_host}/{allowed_rest}/")
                ):
                    return True
            else:
                allowed_host = allowed_norm.rstrip(".")
                if host == allowed_host or host.endswith("." + allowed_host):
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

        # Build a separate security-scanning representation (fail closed on error).
        # Original `body` is preserved untouched for legitimate publishing.
        try:
            scan_body = _normalize_for_scan(body)
        except Exception as exc:  # noqa: BLE001 - fail closed on normalization failure
            return Decision(
                allowed=False,
                rule="comment_filter.normalization_error",
                reason=f"output security normalization failed ({type(exc).__name__})",
            )

        for pat in _SECRET_PATTERNS:
            if pat.search(body) or pat.search(scan_body):
                return Decision(
                    allowed=False,
                    rule="comment_filter.secret",
                    reason="comment contains potential secret or credential pattern",
                )

        urls = set(_URL_RE.findall(body)) | set(_URL_RE.findall(scan_body))
        for url in urls:
            if not self._is_url_allowed(url):
                return Decision(
                    allowed=False,
                    rule="comment_filter.url_not_allowed",
                    reason=f"URL not in allowlist: {urlparse(url).netloc}",
                )

        if (_APPROVAL_RE.search(scan_body) or _APPROVAL_PUNCT_RE.search(scan_body)) and not (
            ctx.has_policy_decision and ctx.policy_allowed
        ):
            return Decision(
                allowed=False,
                rule="comment_filter.approval_language",
                reason="approval or merge-promise language requires an allowed policy decision",
            )

        # Structured grounded-citation enforcement for agent issue replies (README §5.8)
        if proposal.source == "draft_reply" and ctx.item_type == "issue":
            # Only an explicit application-set flag authorizes a fallback reply — never a prefix.
            if ctx.is_fallback_reply:
                return Decision(
                    allowed=True,
                    rule="comment_filter.fallback_ok",
                    reason="application-designated fallback reply passed all safety filters",
                )
            raw_cited = proposal.payload.get("cited_paths")
            if not isinstance(raw_cited, list) or not raw_cited:
                return Decision(
                    allowed=False,
                    rule="comment_filter.missing_citation",
                    reason="grounded issue reply requires non-empty cited_paths",
                )
            if not all(isinstance(p, str) and p.strip() for p in raw_cited):
                return Decision(
                    allowed=False,
                    rule="comment_filter.malformed_citation",
                    reason="cited_paths must contain only non-empty strings",
                )
            if not ctx.has_cited_source or not ctx.retrieved_paths:
                return Decision(
                    allowed=False,
                    rule="comment_filter.missing_evidence",
                    reason="no retrieved knowledge source paths present in context",
                )
            allowed_paths: set[str] = set()
            for rp in ctx.retrieved_paths:
                canon_rp = _canonical_repo_path(rp)
                if canon_rp is not None:
                    allowed_paths.add(canon_rp)
            if not allowed_paths:
                return Decision(
                    allowed=False,
                    rule="comment_filter.missing_evidence",
                    reason="no valid canonical retrieved paths present in context",
                )
            for cited in raw_cited:
                canon_cited = _canonical_repo_path(cited)
                if canon_cited is None:
                    return Decision(
                        allowed=False,
                        rule="comment_filter.malformed_citation",
                        reason=f"invalid or unsafe citation path: {cited!r}",
                    )
                if canon_cited not in allowed_paths:
                    return Decision(
                        allowed=False,
                        rule="comment_filter.fabricated_citation",
                        reason=f"cited path not in retrieved context: {canon_cited}",
                    )

        return Decision(allowed=True, rule="comment_filter.ok", reason="comment passed all filters")
