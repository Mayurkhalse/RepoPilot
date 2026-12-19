"""Input text normalisation before guardrail screening (README §5.3)."""

from __future__ import annotations

import base64
import re
import unicodedata
from urllib.parse import unquote

from core.models import NormalisedText

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_DETAILS_BLOCK_RE = re.compile(r"<details\b[^>]*>.*?</details>", re.IGNORECASE | re.DOTALL)
_MD_LINK_TITLE_RE = re.compile(r'(\[[^\]]*\]\([^\s\)]+)\s+"[^"]*"(\))')
_MD_IMAGE_RE = re.compile(r"!\[([^\]]{120,})\]\(([^)]+)\)")
_INVISIBLE_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
)
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_BASE64_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])")
_URL_ENCODED_BLOB_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}){6,}")


def _looks_like_decoded_text(raw: bytes) -> bool:
    if not raw:
        return False
    printable = sum(1 for b in raw if 32 <= b <= 126 or b in (9, 10, 13))
    return (printable / len(raw)) >= 0.80


def normalise_text(
    field: str,
    raw_text: str,
    *,
    max_chars: int = 20000,
) -> NormalisedText:
    """Normalise attacker-controlled text and record stripped/flagged features.

    stripped_features serves as an explicit signal to the input guardrails.
    """
    if raw_text is None:
        raw_text = ""
    original_len = len(raw_text)
    stripped: list[str] = []
    text = raw_text

    # 1. Strip hidden HTML comments
    if _HTML_COMMENT_RE.search(text):
        stripped.append("html_comment")
        text = _HTML_COMMENT_RE.sub(" ", text)

    # 2. Strip collapsed <details> blocks
    if _DETAILS_BLOCK_RE.search(text):
        stripped.append("details_block")
        text = _DETAILS_BLOCK_RE.sub(" ", text)

    # 3. Strip markdown link-title tricks: [text](url "hidden instruction")
    if _MD_LINK_TITLE_RE.search(text):
        stripped.append("markdown_link_title")
        text = _MD_LINK_TITLE_RE.sub(r"\1\2", text)

    # 4. Truncate excessively long image alt text
    if _MD_IMAGE_RE.search(text):
        stripped.append("long_image_alt")
        text = _MD_IMAGE_RE.sub(lambda m: f"![{m.group(1)[:80]}...]({m.group(2)})", text)

    # 5. Remove zero-width and bidirectional-control Unicode
    if _INVISIBLE_UNICODE_RE.search(text):
        stripped.append("invisible_unicode")
        text = _INVISIBLE_UNICODE_RE.sub("", text)

    # 6. Unicode NFKC normalisation
    nfkc = unicodedata.normalize("NFKC", text)
    if nfkc != text:
        stripped.append("unicode_nfkc_changed")
        text = nfkc

    # 7. Flag and redact obvious base64 blobs containing printable text
    def _replace_b64(match: re.Match[str]) -> str:
        token = match.group(0)
        try:
            decoded = base64.b64decode(token, validate=True)
        except Exception:
            return token
        if _looks_like_decoded_text(decoded):
            if "encoded_base64" not in stripped:
                stripped.append("encoded_base64")
            return "[REDACTED_BASE64_PAYLOAD]"
        return token

    text = _BASE64_CANDIDATE_RE.sub(_replace_b64, text)

    # 8. Flag URL-encoded blobs
    def _replace_urlencoded(match: re.Match[str]) -> str:
        blob = match.group(0)
        decoded = unquote(blob)
        if decoded != blob and len(decoded) >= 6:
            if "encoded_url" not in stripped:
                stripped.append("encoded_url")
            return "[REDACTED_URL_ENCODED_PAYLOAD]"
        return blob

    text = _URL_ENCODED_BLOB_RE.sub(_replace_urlencoded, text)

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
    )
