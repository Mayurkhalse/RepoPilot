"""ULID generation and correlation ID context management."""

from __future__ import annotations

import contextvars
import os
import time
import uuid

_CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

_correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "repopilot_correlation_id", default=""
)


def new_ulid(timestamp_ms: int | None = None) -> str:
    """Generate a lexicographically sortable 26-character Crockford Base32 ULID."""
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1000)
    if timestamp_ms < 0 or timestamp_ms >= (1 << 48):
        raise ValueError("timestamp_ms out of 48-bit ULID range")

    ts_bytes = timestamp_ms.to_bytes(6, byteorder="big")
    rand_bytes = os.urandom(10)
    raw = int.from_bytes(ts_bytes + rand_bytes, byteorder="big")

    chars = ["0"] * 26
    for i in range(25, -1, -1):
        chars[i] = _CROCKFORD_ALPHABET[raw & 0x1F]
        raw >>= 5
    return "".join(chars)


def new_correlation_id() -> str:
    """Return a new UUID4 string suitable as a fallback correlation ID."""
    return str(uuid.uuid4())


def set_correlation_id(correlation_id: str) -> contextvars.Token[str]:
    """Bind correlation ID to the current execution context."""
    return _correlation_id_var.set(correlation_id)


def get_correlation_id() -> str:
    """Return the active correlation ID, or empty string if unset."""
    return _correlation_id_var.get()


def reset_correlation_id(token: contextvars.Token[str]) -> None:
    """Restore previous correlation ID context."""
    _correlation_id_var.reset(token)
