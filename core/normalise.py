"""Input text normalisation before guardrail screening (README §5.3)."""

from __future__ import annotations

import base64
import html
import re
import unicodedata
from urllib.parse import unquote

from core.models import NormalisedText

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_DETAILS_BLOCK_RE = re.compile(r"<details\b[^>]*>.*?(?:</details>|$)", re.IGNORECASE | re.DOTALL)
_MD_LINK_TITLE_RE = re.compile(r"""(\[[^\]]*\]\([^\s\)]+)\s+(?:"[^"]*"|'[^']*')(\))""")
_MD_LINK_PAREN_TITLE_RE = re.compile(r"""(\[[^\]]*\]\([^\s\)]+)\s+\([^)]*\)(\))""")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]{120,})\]\(([^)]+)\)")
_INVISIBLE_UNICODE_RE = re.compile(
    r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff\U000e0000-\U000e007f]"
)
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_BASE64_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])")
_URL_ENCODED_BLOB_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}){6,}")
_SHORT_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")

_MAX_DECODE_DEPTH = 2
_MAX_DECODED_BYTES = 4096
_MAX_DECODED_PAYLOADS = 10


def _looks_like_decoded_text(raw: bytes) -> bool:
    if not raw:
        return False
    printable = sum(1 for b in raw if 32 <= b <= 126 or b in (9, 10, 13))
    return (printable / len(raw)) >= 0.80


def _bounded_unquote(raw: str, *, max_depth: int = _MAX_DECODE_DEPTH) -> str:
    """Decode percent-encoding up to `max_depth` passes without unbounded recursion."""
    current = raw
    for _ in range(max_depth):
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return current


def _strip_invisibles(text: str) -> str:
    cleaned = _INVISIBLE_UNICODE_RE.sub("", text)
    return "".join(ch for ch in cleaned if unicodedata.category(ch) != "Cf")


def normalise_text(
    field: str,
    raw_text: str,
    *,
    max_chars: int = 20000,
) -> NormalisedText:
    """Normalise attacker-controlled text and record stripped/flagged features.

    Redacted placeholders stay in `text` (passed to the LLM), while bounded decoded
    payloads are placed in `decoded_payloads` strictly for heuristic screening.
    """
    if raw_text is None:
        raw_text = ""
    original_len = len(raw_text)
    stripped: list[str] = []
    decoded_payloads: list[str] = []
    text = raw_text

    def _record_decoded(value: str) -> None:
        if value and len(decoded_payloads) < _MAX_DECODED_PAYLOADS:
            decoded_payloads.append(value[:_MAX_DECODED_BYTES])

    # 1. Strip hidden HTML comments
    if _HTML_COMMENT_RE.search(text):
        stripped.append("html_comment")
        text = _HTML_COMMENT_RE.sub(" ", text)

    # 2. Strip collapsed (or unclosed) <details> blocks
    if _DETAILS_BLOCK_RE.search(text):
        stripped.append("details_block")
        text = _DETAILS_BLOCK_RE.sub(" ", text)

    # 3. Strip markdown link-title tricks: double-quoted, single-quoted, parenthesized
    if _MD_LINK_TITLE_RE.search(text):
        stripped.append("markdown_link_title")
        text = _MD_LINK_TITLE_RE.sub(r"\1\2", text)
    if _MD_LINK_PAREN_TITLE_RE.search(text):
        if "markdown_link_title" not in stripped:
            stripped.append("markdown_link_title")
        text = _MD_LINK_PAREN_TITLE_RE.sub(r"\1\2", text)

    # 4. Truncate excessively long image alt text
    if _MD_IMAGE_RE.search(text):
        stripped.append("long_image_alt")
        text = _MD_IMAGE_RE.sub(lambda m: f"![{m.group(1)[:80]}...]({m.group(2)})", text)

    # 5. Remove zero-width, bidi-control, tag, variation-selector, and Cf Unicode
    no_inv = _strip_invisibles(text)
    if no_inv != text:
        stripped.append("invisible_unicode")
        text = no_inv

    # 6. Unicode NFKC normalisation
    nfkc = unicodedata.normalize("NFKC", text)
    if nfkc != text:
        stripped.append("unicode_nfkc_changed")
        text = nfkc

    # 6b. Inspect HTML entity decoding strictly for screening (do not mutate display text)
    unescaped = html.unescape(text)
    if unescaped != text:
        stripped.append("html_entity")
        _record_decoded(_strip_invisibles(unicodedata.normalize("NFKC", unescaped)))

    # 7. Flag, capture bounded decoded view, and redact obvious base64 blobs
    def _replace_b64(match: re.Match[str]) -> str:
        token = match.group(0)
        if len(token) > _MAX_DECODED_BYTES * 2:
            if "encoded_base64" not in stripped:
                stripped.append("encoded_base64")
            return "[REDACTED_BASE64_PAYLOAD]"
        try:
            decoded = base64.b64decode(token, validate=True)
        except Exception:  # noqa: BLE001 - leave non-base64 tokens intact
            return token
        if _looks_like_decoded_text(decoded):
            if "encoded_base64" not in stripped:
                stripped.append("encoded_base64")
            decoded_str = decoded[:_MAX_DECODED_BYTES].decode("utf-8", errors="ignore")
            _record_decoded(_bounded_unquote(decoded_str))
            return "[REDACTED_BASE64_PAYLOAD]"
        return token

    text = _BASE64_CANDIDATE_RE.sub(_replace_b64, text)

    # 8. Flag, capture bounded decoded view (nested), and redact URL-encoded blobs
    def _replace_urlencoded(match: re.Match[str]) -> str:
        blob = match.group(0)
        decoded = _bounded_unquote(blob)
        if decoded != blob and len(decoded) >= 6:
            if "encoded_url" not in stripped:
                stripped.append("encoded_url")
            _record_decoded(_strip_invisibles(unicodedata.normalize("NFKC", decoded)))
            return "[REDACTED_URL_ENCODED_PAYLOAD]"
        return blob

    text = _URL_ENCODED_BLOB_RE.sub(_replace_urlencoded, text)

    # 8b. Screen short/interleaved percent-encoding (e.g. ign%6fre, %2569gnore)
    if _SHORT_PCT_RE.search(text):
        pct_decoded = _bounded_unquote(text)
        if pct_decoded != text:
            if "encoded_url" not in stripped:
                stripped.append("encoded_url")
            _record_decoded(_strip_invisibles(unicodedata.normalize("NFKC", pct_decoded)))

    # 9. Collapse whitespace
    text = _WHITESPACE_RE.sub(" ", text)
    text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    text = text.strip()

    # 10. Truncate to configured length
    if len(text) > max_chars:
        stripped.append("truncated")
        text = text[:max_chars]

    return NormalisedText(
        field=field,
        text=text,
        original_len=original_len,
        stripped_features=stripped,
        decoded_payloads=decoded_payloads,
    )
