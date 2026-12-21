"""Thread-safe GitHub App installation-token cache reusing `core.github_client`.

Strictly keys cached tokens by `(installation_id, tuple(sorted(permissions.items())))`
so a write-capable token can never be returned to a read-only caller.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from core.errors import ExternalServiceError
from core.github_client import GitHubRESTClient, mint_installation_token

_DEFAULT_TOKEN_TTL_SECONDS = 50 * 60  # GitHub tokens expire after 60 min; refresh 10 min early


class InstallationTokenProvider:
    """Mints and caches scoped GitHub App installation tokens with expiry."""

    def __init__(
        self,
        *,
        app_id: str,
        private_key_pem: str,
        ttl_seconds: int = _DEFAULT_TOKEN_TTL_SECONDS,
        minter: Callable[..., str] = mint_installation_token,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app_id = app_id.strip()
        self._private_key_pem = private_key_pem
        self._ttl_seconds = max(60, int(ttl_seconds))
        self._minter = minter
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[tuple[int, tuple[tuple[str, str], ...]], tuple[str, float]] = {}

    def get_token(
        self,
        installation_id: int,
        *,
        permissions: dict[str, str],
    ) -> str:
        if isinstance(installation_id, bool) or installation_id <= 0:
            raise ExternalServiceError("Invalid installation_id for token minting")
        if not self._app_id or not self._private_key_pem:
            raise ExternalServiceError("GitHub App credentials are not configured")
        if not permissions:
            raise ExternalServiceError("Explicit GitHub token permissions are required")

        cache_key = (installation_id, tuple(sorted(permissions.items())))
        now = self._clock()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and cached[1] > now:
                return cached[0]

        # Mint outside lock so slow GitHub calls do not serialize unrelated installations.
        token = self._minter(
            self._app_id,
            self._private_key_pem,
            installation_id,
            permissions=dict(permissions),
        )
        with self._lock:
            self._cache[cache_key] = (token, self._clock() + self._ttl_seconds)
        return token

    def client(self, installation_id: int, *, permissions: dict[str, str]) -> GitHubRESTClient:
        token = self.get_token(installation_id, permissions=permissions)
        return GitHubRESTClient(token)
