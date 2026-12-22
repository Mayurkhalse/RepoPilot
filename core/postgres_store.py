"""PostgreSQL adapter implementing the `DynamoDBStore` protocol (free-deployment branch).

Preserves exact M1-M4 security and single-table semantics:
- Typed Base64 JSONB serialization for raw `bytes` (e.g. float32 embedding vectors).
- `COLLATE "C"` byte ordering matching DynamoDB / Python lexicographic sorting.
- Literal prefix matching (`left(sk, char_length(%s)) = %s`), immune to LIKE wildcards.
- TTL-aware reads, conditional inserts (`if_not_exists=True`), and atomic counters.
- Ownership-conditioned deletes (`expected_job_id`) raising `ExternalServiceError`.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.errors import ExternalServiceError

_BYTES_MARKER = "__bytes_b64__"


def encode_json_value(value: Any) -> Any:
    """Recursively encode raw bytes so PostgreSQL JSONB stores them losslessly."""
    if isinstance(value, (bytes, bytearray)):
        return {_BYTES_MARKER: base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {str(k): encode_json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [encode_json_value(v) for v in value]
    if isinstance(value, tuple):
        return [encode_json_value(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def decode_json_value(value: Any) -> Any:
    """Recursively decode typed Base64 byte wrappers back into Python `bytes`."""
    if isinstance(value, dict):
        if len(value) == 1 and _BYTES_MARKER in value and isinstance(value[_BYTES_MARKER], str):
            return base64.b64decode(value[_BYTES_MARKER].encode("ascii"))
        return {k: decode_json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode_json_value(v) for v in value]
    return value


def _ttl_to_timestamptz(raw_ttl: Any) -> datetime | None:
    if raw_ttl is None or isinstance(raw_ttl, bool):
        return None
    try:
        return datetime.fromtimestamp(int(raw_ttl), tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def apply_schema(conn: Any, schema_path: Path | None = None) -> None:
    """Execute idempotent SQL schema initialization on a PostgreSQL connection."""
    path = schema_path or Path(__file__).resolve().parent.parent / "db" / "schema.sql"
    sql = path.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.commit()


def create_connection_pool(
    database_url: str,
    *,
    min_size: int = 1,
    max_size: int = 5,
) -> Any:
    """Create a bounded psycopg connection pool (lazy import for test portability)."""
    if not database_url or not database_url.strip():
        raise ExternalServiceError("DATABASE_URL must be configured")
    try:
        from psycopg_pool import ConnectionPool  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ExternalServiceError(
            "psycopg[pool] is required for PostgresStore; install repopilot[free]"
        ) from exc
    return ConnectionPool(
        conninfo=database_url,
        min_size=max(1, min_size),
        max_size=max(min_size, max_size),
        check=ConnectionPool.check_connection,
        open=True,
    )


class PostgresStore:
    """Production PostgreSQL store implementing the `DynamoDBStore` protocol."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> dict[str, Any] | None:
        # PostgreSQL READ COMMITTED is already strongly consistent for committed writes.
        _ = consistent_read
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT data FROM kv_items
                    WHERE pk = %s AND sk = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                    """,
                    (pk, sk),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                raw = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                return dict(decode_json_value(raw))
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL get_item failed: {exc}") from exc

    def put_item(self, item: dict[str, Any], *, if_not_exists: bool = False) -> bool:
        pk = str(item["PK"])
        sk = str(item["SK"])
        encoded = encode_json_value(item)
        payload_json = json.dumps(encoded)
        expires_at = _ttl_to_timestamptz(item.get("ttl"))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                if if_not_exists:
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
                        (pk, sk, payload_json, expires_at),
                    )
                    inserted = cur.fetchone() is not None
                    conn.commit()
                    return inserted
                cur.execute(
                    """
                    INSERT INTO kv_items (pk, sk, data, expires_at)
                    VALUES (%s, %s, %s::jsonb, %s)
                    ON CONFLICT (pk, sk) DO UPDATE
                      SET data = EXCLUDED.data,
                          expires_at = EXCLUDED.expires_at
                    """,
                    (pk, sk, payload_json, expires_at),
                )
                conn.commit()
                return True
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL put_item failed: {exc}") from exc

    def delete_item(self, pk: str, sk: str, *, expected_job_id: str | None = None) -> None:
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                if expected_job_id is not None:
                    cur.execute(
                        """
                        DELETE FROM kv_items
                        WHERE pk = %s AND sk = %s
                          AND (expires_at IS NULL OR expires_at > NOW())
                          AND data->>'job_id' = %s
                        """,
                        (pk, sk, expected_job_id),
                    )
                    if cur.rowcount == 0:
                        conn.rollback()
                        raise ExternalServiceError(
                            "PostgreSQL conditional delete failed: lock owner mismatch"
                        )
                else:
                    cur.execute("DELETE FROM kv_items WHERE pk = %s AND sk = %s", (pk, sk))
                conn.commit()
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL delete_item failed: {exc}") from exc

    def query_prefix(
        self, pk: str, sk_prefix: str, *, consistent_read: bool = False
    ) -> list[dict[str, Any]]:
        _ = consistent_read
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT data FROM kv_items
                    WHERE pk = %s
                      AND left(sk, char_length(%s)) = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                    ORDER BY sk COLLATE "C"
                    """,
                    (pk, sk_prefix, sk_prefix),
                )
                rows = cur.fetchall()
                results: list[dict[str, Any]] = []
                for row in rows:
                    raw = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                    results.append(dict(decode_json_value(raw)))
                return results
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL query_prefix failed: {exc}") from exc

    def query_prefix_page(
        self,
        pk: str,
        sk_prefix: str,
        *,
        limit: int = 50,
        offset: int = 0,
        consistent_read: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        """Database-level paginated prefix query returning `(rows, total_count)`."""
        _ = consistent_read
        bounded_limit = max(1, min(200, int(limit)))
        bounded_offset = max(0, int(offset))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM kv_items
                    WHERE pk = %s
                      AND left(sk, char_length(%s)) = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                    """,
                    (pk, sk_prefix, sk_prefix),
                )
                total = int((cur.fetchone() or (0,))[0])
                cur.execute(
                    """
                    SELECT data FROM kv_items
                    WHERE pk = %s
                      AND left(sk, char_length(%s)) = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                    ORDER BY sk COLLATE "C"
                    LIMIT %s OFFSET %s
                    """,
                    (pk, sk_prefix, sk_prefix, bounded_limit, bounded_offset),
                )
                rows = cur.fetchall()
                results: list[dict[str, Any]] = []
                for row in rows:
                    raw = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                    results.append(dict(decode_json_value(raw)))
                return results, total
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL query_prefix_page failed: {exc}") from exc

    def query_open_prs_page(
        self,
        pk: str,
        sk_prefix: str = "ITEM#pr#",
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """SQL-level paginated query returning only open (non-closed, non-merged) PR items."""
        bounded_limit = max(1, min(200, int(limit)))
        bounded_offset = max(0, int(offset))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM kv_items
                    WHERE pk = %s
                      AND left(sk, char_length(%s)) = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                      AND UPPER(COALESCE(data->>'state', 'OPEN')) NOT IN ('CLOSED', 'MERGED')
                    """,
                    (pk, sk_prefix, sk_prefix),
                )
                total = int((cur.fetchone() or (0,))[0])
                cur.execute(
                    """
                    SELECT data FROM kv_items
                    WHERE pk = %s
                      AND left(sk, char_length(%s)) = %s
                      AND (expires_at IS NULL OR expires_at > NOW())
                      AND UPPER(COALESCE(data->>'state', 'OPEN')) NOT IN ('CLOSED', 'MERGED')
                    ORDER BY sk COLLATE "C"
                    LIMIT %s OFFSET %s
                    """,
                    (pk, sk_prefix, sk_prefix, bounded_limit, bounded_offset),
                )
                rows = cur.fetchall()
                results: list[dict[str, Any]] = []
                for row in rows:
                    raw = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                    results.append(dict(decode_json_value(raw)))
                return results, total
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL query_open_prs_page failed: {exc}") from exc

    def increment_counter(self, pk: str, sk: str, ttl_seconds: int) -> int:
        bounded_ttl = max(1, int(ttl_seconds))
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO counters (pk, sk, count, expires_at)
                    VALUES (%s, %s, 1, NOW() + make_interval(secs => %s))
                    ON CONFLICT (pk, sk) DO UPDATE
                      SET count = CASE
                            WHEN counters.expires_at <= NOW() THEN 1
                            ELSE counters.count + 1
                          END,
                          expires_at = CASE
                            WHEN counters.expires_at <= NOW() THEN EXCLUDED.expires_at
                            ELSE counters.expires_at
                          END
                    RETURNING count
                    """,
                    (pk, sk, bounded_ttl),
                )
                row = cur.fetchone()
                conn.commit()
                if row is None:
                    raise ExternalServiceError("PostgreSQL increment_counter returned no row")
                return int(row[0])
        except ExternalServiceError:
            raise
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL increment_counter failed: {exc}") from exc

    def purge_expired(self) -> tuple[int, int]:
        """Delete expired rows from `kv_items` and `counters` (for periodic maintenance)."""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM kv_items WHERE expires_at IS NOT NULL AND expires_at <= NOW()"
                )
                kv_deleted = int(cur.rowcount or 0)
                cur.execute("DELETE FROM counters WHERE expires_at <= NOW()")
                ctr_deleted = int(cur.rowcount or 0)
                conn.commit()
                return kv_deleted, ctr_deleted
        except Exception as exc:
            raise ExternalServiceError(f"PostgreSQL purge_expired failed: {exc}") from exc
