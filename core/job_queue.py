"""PostgreSQL durable FIFO job queue replacing SQS FIFO + DLQ (free-deployment branch).

Guarantees:
- Atomic webhook delivery deduplication + job enqueue in a single transaction.
- Strict head-of-line FIFO ordering per `group_key` (no overtaking running/pending jobs).
- At most one `running` job per `group_key` (enforced by claim SQL and partial unique index).
- Worker-owned leases (`locked_by`), renewal, stale-worker rejection, retry backoff, and DLQ.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.ddb import delivery_key
from core.errors import ExternalServiceError
from core.postgres_store import encode_json_value

_DEDUPE_TTL_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True)
class JobRecord:
    id: int
    dedup_key: str
    group_key: str
    payload: dict[str, Any]
    status: str
    attempts: int
    max_attempts: int
    locked_by: str | None = None


class PostgresJobQueue:
    """Durable PostgreSQL job queue implementing `EventQueue` + worker lifecycle operations."""

    def __init__(self, pool: Any, *, max_attempts: int = 5) -> None:
        self._pool = pool
        self._max_attempts = max(1, int(max_attempts))

    def send_fifo(
        self,
        *,
        body: str,
        message_group_id: str,
        deduplication_id: str,
    ) -> str:
        """Enqueue a job idempotently, matching the `EventQueue.send_fifo` protocol."""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jobs (dedup_key, group_key, payload, status, max_attempts)
                    VALUES (%s, %s, %s::jsonb, 'pending', %s)
                    ON CONFLICT (dedup_key) DO NOTHING
                    RETURNING id
                    """,
                    (deduplication_id, message_group_id, body, self._max_attempts),
                )
                row = cur.fetchone()
                conn.commit()
                if row is None:
                    return f"dedup-{deduplication_id}"
                return str(row[0])
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL job enqueue failed: {exc}") from exc

    def enqueue_webhook_atomic(
        self,
        *,
        delivery_id: str,
        event_name: str,
        group_key: str,
        envelope: dict[str, Any],
        dedupe_ttl_seconds: int = _DEDUPE_TTL_SECONDS,
    ) -> tuple[bool, str]:
        """Atomically persist `DELIVERY#` dedupe and enqueue its job in one ACID transaction.

        Returns `(accepted, job_id_or_duplicate)`.
        """
        pk, sk = delivery_key(delivery_id)
        now_ts = int(time.time())
        expires_at = datetime.fromtimestamp(now_ts + max(1, dedupe_ttl_seconds), tz=UTC)
        dedupe_item = {
            "PK": pk,
            "SK": sk,
            "event_name": event_name,
            "received_at": now_ts,
            "ttl": now_ts + max(1, dedupe_ttl_seconds),
        }
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO kv_items (pk, sk, data, expires_at)
                    VALUES (%s, %s, %s::jsonb, %s)
                    ON CONFLICT (pk, sk) DO UPDATE
                      SET data = EXCLUDED.data,
                          expires_at = EXCLUDED.expires_at
                      WHERE kv_items.expires_at IS NOT NULL
                        AND kv_items.expires_at <= NOW()
                    RETURNING 1
                    """,
                    (pk, sk, json.dumps(encode_json_value(dedupe_item)), expires_at),
                )
                if cur.fetchone() is None:
                    conn.commit()
                    return False, f"dedup-{delivery_id}"

                cur.execute(
                    """
                    INSERT INTO jobs (dedup_key, group_key, payload, status, max_attempts)
                    VALUES (%s, %s, %s::jsonb, 'pending', %s)
                    ON CONFLICT (dedup_key) DO NOTHING
                    RETURNING id
                    """,
                    (
                        delivery_id,
                        group_key,
                        json.dumps(encode_json_value(envelope)),
                        self._max_attempts,
                    ),
                )
                job_row = cur.fetchone()
                conn.commit()
                if job_row is None:
                    return False, f"dedup-{delivery_id}"
                return True, str(job_row[0])
        except Exception as exc:
            raise ExternalServiceError(f"Atomic webhook enqueue failed: {exc}") from exc

    def claim_next(self, *, worker_id: str, lease_seconds: int = 120) -> JobRecord | None:
        """Atomically claim the next eligible FIFO head-of-line job."""
        bounded_lease = max(10, int(lease_seconds))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    WITH candidate AS (
                      SELECT j.id
                      FROM jobs j
                      WHERE j.status = 'pending'
                        AND j.run_after <= NOW()
                        AND NOT EXISTS (
                          SELECT 1 FROM jobs j2
                          WHERE j2.group_key = j.group_key
                            AND (
                              j2.status = 'running'
                              OR (j2.status = 'pending' AND j2.id < j.id)
                            )
                        )
                      ORDER BY j.id
                      LIMIT 1
                      FOR UPDATE SKIP LOCKED
                    )
                    UPDATE jobs
                    SET status = 'running',
                        locked_by = %s,
                        lease_until = NOW() + make_interval(secs => %s),
                        attempts = attempts + 1,
                        updated_at = NOW()
                    FROM candidate
                    WHERE jobs.id = candidate.id
                    RETURNING
                        jobs.id, jobs.dedup_key, jobs.group_key, jobs.payload,
                        jobs.status, jobs.attempts, jobs.max_attempts, jobs.locked_by
                    """,
                    (worker_id, bounded_lease),
                )
                row = cur.fetchone()
                conn.commit()
                if row is None:
                    return None
                payload = json.loads(row[3]) if isinstance(row[3], str) else row[3]
                return JobRecord(
                    id=int(row[0]),
                    dedup_key=str(row[1]),
                    group_key=str(row[2]),
                    payload=dict(payload),
                    status=str(row[4]),
                    attempts=int(row[5]),
                    max_attempts=int(row[6]),
                    locked_by=str(row[7]) if row[7] is not None else None,
                )
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL job claim failed: {exc}") from exc

    def renew_lease(self, *, job_id: int, worker_id: str, lease_seconds: int = 120) -> bool:
        """Extend lease only if `worker_id` still owns the running job."""
        bounded_lease = max(10, int(lease_seconds))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jobs
                    SET lease_until = NOW() + make_interval(secs => %s),
                        updated_at = NOW()
                    WHERE id = %s AND status = 'running' AND locked_by = %s
                    """,
                    (bounded_lease, job_id, worker_id),
                )
                ok = int(cur.rowcount or 0) == 1
                conn.commit()
                return ok
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL lease renewal failed: {exc}") from exc

    def ack(self, *, job_id: int, worker_id: str) -> bool:
        """Mark job done only if `worker_id` still owns it (rejects stale workers)."""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'done',
                        lease_until = NULL,
                        locked_by = NULL,
                        updated_at = NOW()
                    WHERE id = %s AND status = 'running' AND locked_by = %s
                    """,
                    (job_id, worker_id),
                )
                ok = int(cur.rowcount or 0) == 1
                conn.commit()
                return ok
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL job ack failed: {exc}") from exc

    def fail_or_dlq(
        self,
        *,
        job_id: int,
        worker_id: str,
        error: str,
        base_backoff_seconds: int = 10,
    ) -> str | None:
        """Retry with exponential backoff or move to `dead` (DLQ) if attempts exhausted.

        Returns the resulting status (`'pending'` or `'dead'`), or `None` if worker lost ownership.
        """
        safe_error = (error or "")[:500]
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = CASE
                          WHEN attempts >= max_attempts THEN 'dead'
                          ELSE 'pending'
                        END,
                        run_after = CASE
                          WHEN attempts >= max_attempts THEN run_after
                          ELSE NOW() + make_interval(
                            secs => LEAST(3600, %s * POWER(2, GREATEST(0, attempts - 1)))
                          )
                        END,
                        lease_until = NULL,
                        locked_by = NULL,
                        last_error = %s,
                        updated_at = NOW()
                    WHERE id = %s AND status = 'running' AND locked_by = %s
                    RETURNING status
                    """,
                    (max(1, int(base_backoff_seconds)), safe_error, job_id, worker_id),
                )
                row = cur.fetchone()
                conn.commit()
                return str(row[0]) if row is not None else None
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL job fail_or_dlq failed: {exc}") from exc

    def reclaim_expired_leases(self) -> tuple[int, int]:
        """Recover running jobs with expired leases, DLQ-ing exhausted poison messages."""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = CASE
                          WHEN attempts >= max_attempts THEN 'dead'
                          ELSE 'pending'
                        END,
                        lease_until = NULL,
                        locked_by = NULL,
                        last_error = COALESCE(last_error, 'lease_expired'),
                        updated_at = NOW()
                    WHERE status = 'running'
                      AND lease_until IS NOT NULL
                      AND lease_until < NOW()
                    RETURNING status
                    """
                )
                rows = cur.fetchall()
                conn.commit()
                requeued = sum(1 for r in rows if r[0] == "pending")
                dead = sum(1 for r in rows if r[0] == "dead")
                return requeued, dead
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL lease recovery failed: {exc}") from exc

    @staticmethod
    def _like_repo_prefix(repo_id: str) -> str:
        """Escape SQL LIKE wildcards so repo IDs cannot match other repositories."""
        escaped = str(repo_id).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"{escaped}#%"

    def get_repo_stats(self, repo_id: str) -> dict[str, Any]:
        """Return bounded queue health stats scoped strictly to `repo_id`."""
        prefix = self._like_repo_prefix(repo_id)
        counts = {"pending": 0, "running": 0, "done": 0, "dead": 0}
        last_done_at: str | None = None
        oldest_pending_at: str | None = None
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT status, COUNT(*) FROM jobs
                    WHERE group_key LIKE %s ESCAPE '\\'
                    GROUP BY status
                    """,
                    (prefix,),
                )
                for status, cnt in cur.fetchall():
                    if str(status) in counts:
                        counts[str(status)] = int(cnt)
                cur.execute(
                    """
                    SELECT MAX(updated_at) FROM jobs
                    WHERE group_key LIKE %s ESCAPE '\\' AND status = 'done'
                    """,
                    (prefix,),
                )
                row_done = cur.fetchone()
                if row_done and row_done[0] is not None:
                    last_done_at = row_done[0].isoformat()
                cur.execute(
                    """
                    SELECT MIN(created_at) FROM jobs
                    WHERE group_key LIKE %s ESCAPE '\\' AND status = 'pending'
                    """,
                    (prefix,),
                )
                row_pend = cur.fetchone()
                if row_pend and row_pend[0] is not None:
                    oldest_pending_at = row_pend[0].isoformat()
            return {
                "available": True,
                **counts,
                "lastSuccessAt": last_done_at,
                "oldestPendingAt": oldest_pending_at,
            }
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL queue stats failed: {exc}") from exc

    def list_repo_jobs(
        self,
        repo_id: str,
        *,
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return paginated job execution history scoped strictly to `repo_id`."""
        prefix = self._like_repo_prefix(repo_id)
        bounded_limit = max(1, min(200, int(limit)))
        bounded_offset = max(0, int(offset))
        valid_status = status if status in {"pending", "running", "done", "dead"} else ""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                if valid_status:
                    cur.execute(
                        "SELECT COUNT(*) FROM jobs "
                        "WHERE group_key LIKE %s ESCAPE '\\' AND status = %s",
                        (prefix, valid_status),
                    )
                    total = int((cur.fetchone() or (0,))[0])
                    cur.execute(
                        """
                        SELECT id, group_key, status, attempts, max_attempts,
                               last_error, created_at, updated_at,
                               payload->>'event_name'
                        FROM jobs
                        WHERE group_key LIKE %s ESCAPE '\\' AND status = %s
                        ORDER BY created_at DESC, id DESC
                        LIMIT %s OFFSET %s
                        """,
                        (prefix, valid_status, bounded_limit, bounded_offset),
                    )
                else:
                    cur.execute(
                        "SELECT COUNT(*) FROM jobs WHERE group_key LIKE %s ESCAPE '\\'",
                        (prefix,),
                    )
                    total = int((cur.fetchone() or (0,))[0])
                    cur.execute(
                        """
                        SELECT id, group_key, status, attempts, max_attempts,
                               last_error, created_at, updated_at,
                               payload->>'event_name'
                        FROM jobs
                        WHERE group_key LIKE %s ESCAPE '\\'
                        ORDER BY created_at DESC, id DESC
                        LIMIT %s OFFSET %s
                        """,
                        (prefix, bounded_limit, bounded_offset),
                    )
                rows = cur.fetchall()
            items = [
                {
                    "id": int(r[0]),
                    "groupKey": str(r[1]),
                    "status": str(r[2]),
                    "attempts": int(r[3]),
                    "maxAttempts": int(r[4]),
                    "lastError": str(r[5]) if r[5] else None,
                    "createdAt": r[6].isoformat() if hasattr(r[6], "isoformat") else str(r[6]),
                    "updatedAt": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),
                    "eventName": str(r[8] or ""),
                }
                for r in rows
            ]
            return items, total
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL list_repo_jobs failed: {exc}") from exc
