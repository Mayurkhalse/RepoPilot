"""Hourly DynamoDB-backed rate limiter with TTL (README §5.8, §8.1)."""

from __future__ import annotations

from datetime import datetime, timezone

from core.ddb import DynamoDBStore
from core.errors import RateLimitExceededError

_HOUR_TTL_SECONDS = 2 * 3600


def current_hour_bucket(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return dt.strftime("%Y%m%d%H")


class RateLimiter:
    """Enforces per-repo hourly action caps backed by DynamoDB counters."""

    def __init__(self, store: DynamoDBStore) -> None:
        self._store = store

    def _keys(self, repo_id: str, action: str, now: datetime | None = None) -> tuple[str, str]:
        return f"RATE#{repo_id}#{action}", f"HOUR#{current_hour_bucket(now)}"

    def get_count(self, repo_id: str, action: str, now: datetime | None = None) -> int:
        pk, sk = self._keys(repo_id, action, now)
        item = self._store.get_item(pk, sk, consistent_read=True)
        if not item:
            return 0
        return int(item.get("count", 0))

    def check_and_increment(
        self,
        repo_id: str,
        action: str,
        limit: int,
        *,
        now: datetime | None = None,
    ) -> int:
        """Increment counter if under limit; otherwise raise RateLimitExceededError."""
        if limit <= 0:
            raise RateLimitExceededError(f"Rate limit for {action} is {limit} (disabled)")
        current = self.get_count(repo_id, action, now)
        if current >= limit:
            raise RateLimitExceededError(
                f"Hourly rate limit reached for {action}: {current}/{limit}"
            )
        pk, sk = self._keys(repo_id, action, now)
        new_count = self._store.increment_counter(pk, sk, _HOUR_TTL_SECONDS)
        if new_count > limit:
            raise RateLimitExceededError(
                f"Hourly rate limit reached for {action}: {new_count}/{limit}"
            )
        return new_count
