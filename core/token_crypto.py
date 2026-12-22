"""Application-managed symmetric encryption for persisted GitHub user tokens.

Uses `MultiFernet` (AES-128-CBC + HMAC-SHA256) from `cryptography` with keys supplied via
`TOKEN_ENCRYPTION_KEY`. Supports zero-downtime key rotation using comma-separated keys:
`<current_key>,<previous_key_1>,<previous_key_2>`.
Newly encrypted tokens always use the first (current) key; existing tokens encrypted with
older keys remain decryptable until rotated. Never logs plaintext tokens or keys.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class TokenCryptoError(RuntimeError):
    """Raised when token encryption/decryption fails or key configuration is invalid."""


def _derive_fernet_key(raw_key: str) -> bytes:
    cleaned = raw_key.strip()
    if not cleaned:
        raise TokenCryptoError("TOKEN_ENCRYPTION_KEY is required to encrypt persisted tokens")
    try:
        decoded = base64.urlsafe_b64decode(cleaned.encode("ascii"))
        if len(decoded) == 32:
            return base64.urlsafe_b64encode(decoded)
    except ValueError:
        digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)
    digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class TokenCipher:
    """Encrypts and decrypts short strings safely with MultiFernet key rotation."""

    def __init__(self, key_spec: str) -> None:
        parts = [p.strip() for p in (key_spec or "").split(",") if p.strip()]
        if not parts:
            raise TokenCryptoError("TOKEN_ENCRYPTION_KEY is required to encrypt persisted tokens")
        self._fernet = MultiFernet([Fernet(_derive_fernet_key(part)) for part in parts])

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise TokenCryptoError("Stored token could not be decrypted") from exc

    def rotate(self, ciphertext: str) -> str:
        """Re-encrypt an existing ciphertext under the current (first) key."""
        if not ciphertext:
            return ""
        try:
            return self._fernet.rotate(ciphertext.encode("ascii")).decode("ascii")
        except InvalidToken as exc:
            raise TokenCryptoError("Stored token could not be rotated") from exc
