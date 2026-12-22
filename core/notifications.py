"""Free-tier-compatible notification delivery abstraction with idempotency & retries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx


@dataclass(frozen=True)
class NotificationRecord:
    id: int | None
    repo_id: str
    channel: str
    event_kind: str
    dedup_key: str
    target: str
    status: str
    attempts: int
    last_error: str | None
    created_at: str
    updated_at: str


class NotificationStore(Protocol):
    def claim_delivery(
        self,
        *,
        repo_id: str,
        channel: str,
        event_kind: str,
        dedup_key: str,
        target: str,
    ) -> bool: ...

    def mark_delivery(self, dedup_key: str, *, status: str, error: str | None = None) -> None: ...

    def list_deliveries(
        self, repo_id: str, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]: ...


class InMemoryNotificationStore:
    """In-memory notification delivery tracker for unit and integration tests."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._next_id = 1

    def claim_delivery(
        self,
        *,
        repo_id: str,
        channel: str,
        event_kind: str,
        dedup_key: str,
        target: str,
    ) -> bool:
        existing = self._rows.get(dedup_key)
        if existing is not None and existing["status"] != "failed":
            return False
        now_iso = datetime.now(tz=UTC).isoformat()
        if existing is None:
            self._rows[dedup_key] = {
                "id": self._next_id,
                "repoId": repo_id,
                "channel": channel,
                "eventKind": event_kind,
                "dedupKey": dedup_key,
                "target": target,
                "status": "pending",
                "attempts": 1,
                "lastError": None,
                "createdAt": now_iso,
                "updatedAt": now_iso,
            }
            self._next_id += 1
        else:
            existing["status"] = "pending"
            existing["attempts"] = int(existing["attempts"]) + 1
            existing["updatedAt"] = now_iso
        return True

    def mark_delivery(self, dedup_key: str, *, status: str, error: str | None = None) -> None:
        row = self._rows.get(dedup_key)
        if row is None:
            return
        row["status"] = status
        row["lastError"] = error
        row["updatedAt"] = datetime.now(tz=UTC).isoformat()

    def list_deliveries(
        self, repo_id: str, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        matching = [r for r in self._rows.values() if r["repoId"] == str(repo_id)]
        matching.sort(key=lambda r: str(r["createdAt"]), reverse=True)
        return matching[offset : offset + limit], len(matching)


class PostgresNotificationStore:
    """PostgreSQL-backed notification delivery tracker (`notification_deliveries`)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def claim_delivery(
        self,
        *,
        repo_id: str,
        channel: str,
        event_kind: str,
        dedup_key: str,
        target: str,
    ) -> bool:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO notification_deliveries (
                    repo_id, channel, event_kind, dedup_key, target, status, attempts
                )
                VALUES (%s, %s, %s, %s, %s, 'pending', 1)
                ON CONFLICT (dedup_key) DO UPDATE
                  SET status = 'pending',
                      attempts = notification_deliveries.attempts + 1,
                      updated_at = NOW()
                  WHERE notification_deliveries.status = 'failed'
                RETURNING id
                """,
                (repo_id, channel, event_kind, dedup_key, target),
            )
            claimed = cur.fetchone() is not None
            conn.commit()
        return claimed

    def mark_delivery(self, dedup_key: str, *, status: str, error: str | None = None) -> None:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE notification_deliveries
                SET status = %s, last_error = %s, updated_at = NOW()
                WHERE dedup_key = %s
                """,
                (status, (error or "")[:500] or None, dedup_key),
            )
            conn.commit()

    def list_deliveries(
        self, repo_id: str, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        bounded_limit = max(1, min(200, int(limit)))
        bounded_offset = max(0, int(offset))
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM notification_deliveries WHERE repo_id = %s",
                (repo_id,),
            )
            total = int((cur.fetchone() or (0,))[0])
            cur.execute(
                """
                SELECT id, repo_id, channel, event_kind, dedup_key, target,
                       status, attempts, last_error, created_at, updated_at
                FROM notification_deliveries
                WHERE repo_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (repo_id, bounded_limit, bounded_offset),
            )
            rows = cur.fetchall()
        items = [
            {
                "id": int(r[0]),
                "repoId": str(r[1]),
                "channel": str(r[2]),
                "eventKind": str(r[3]),
                "dedupKey": str(r[4]),
                "target": str(r[5]),
                "status": str(r[6]),
                "attempts": int(r[7]),
                "lastError": str(r[8]) if r[8] else None,
                "createdAt": r[9].isoformat() if hasattr(r[9], "isoformat") else str(r[9]),
                "updatedAt": r[10].isoformat() if hasattr(r[10], "isoformat") else str(r[10]),
            }
            for r in rows
        ]
        return items, total


def _is_safe_webhook_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return parsed.scheme == "https" and bool(parsed.netloc)


def send_webhook_notification(
    webhook_url: str,
    *,
    event_kind: str,
    repo_id: str,
    title: str,
    summary: str,
    target: str = "",
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Deliver a privacy-safe JSON webhook notification over HTTPS."""
    if not _is_safe_webhook_url(webhook_url):
        raise ValueError("notification_webhook_must_be_https")
    payload = {
        "text": f"[RepoPilot] {title}: {summary}",
        "event_kind": event_kind,
        "repo_id": repo_id,
        "title": title,
        "summary": summary,
        "target": target,
    }
    with httpx.Client(timeout=10.0, transport=transport) as client:
        resp = client.post(webhook_url, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"webhook_http_{resp.status_code}")


class NotificationService:
    """Idempotent notification dispatcher supporting HTTPS webhook & optional email."""

    def __init__(
        self,
        store: NotificationStore,
        *,
        webhook_url: str = "",
        transport: httpx.BaseTransport | None = None,
        email_provider: Any | None = None,
        email_to: str = "",
        email_enabled: bool = False,
    ) -> None:
        self._store = store
        self._webhook_url = webhook_url.strip()
        self._transport = transport
        self._email_provider = email_provider
        self._email_to = (email_to or "").strip()
        self._email_enabled = bool(email_enabled)

    @property
    def webhook_configured(self) -> bool:
        return bool(self._webhook_url and _is_safe_webhook_url(self._webhook_url))

    @property
    def email_configured(self) -> bool:
        return bool(self._email_enabled and self._email_provider is not None and self._email_to)

    def _notify_email(
        self,
        *,
        repo_id: str,
        event_kind: str,
        dedup_key: str,
        title: str,
        summary: str,
        target: str,
    ) -> str:
        if not self.email_configured:
            return "skipped_disabled"
        email_dedup = f"email:{dedup_key}"
        claimed = self._store.claim_delivery(
            repo_id=repo_id,
            channel="email",
            event_kind=event_kind,
            dedup_key=email_dedup,
            target=target or "default",
        )
        if not claimed:
            return "duplicate_skipped"
        provider = self._email_provider
        if provider is None:
            self._store.mark_delivery(
                email_dedup, status="permanent_failed", error="email_provider_unavailable"
            )
            return "permanent_failed"
        try:
            res = provider.send_email(
                to_address=self._email_to,
                subject=f"[RepoPilot] {title}",
                text_body=f"{title}\n\nRepository: {repo_id}\nEvent: {event_kind}\n\n{summary}",
                idempotency_key=email_dedup,
            )
            if res.sent:
                self._store.mark_delivery(email_dedup, status="sent")
                return "sent"
            status = "failed" if res.retryable else str(res.status or "permanent_failed")
            self._store.mark_delivery(email_dedup, status=status, error=res.error)
            return status
        except Exception as exc:  # noqa: BLE001 - record sanitized error type for retry
            self._store.mark_delivery(email_dedup, status="failed", error=type(exc).__name__)
            return "failed"

    def notify(
        self,
        *,
        repo_id: str,
        event_kind: str,
        dedup_key: str,
        title: str,
        summary: str,
        target: str = "",
    ) -> str:
        webhook_status = "skipped_unconfigured"
        if self.webhook_configured:
            claimed = self._store.claim_delivery(
                repo_id=repo_id,
                channel="webhook",
                event_kind=event_kind,
                dedup_key=dedup_key,
                target=target or "default",
            )
            if not claimed:
                webhook_status = "duplicate_skipped"
            else:
                try:
                    send_webhook_notification(
                        self._webhook_url,
                        event_kind=event_kind,
                        repo_id=repo_id,
                        title=title,
                        summary=summary,
                        target=target,
                        transport=self._transport,
                    )
                    self._store.mark_delivery(dedup_key, status="sent")
                    webhook_status = "sent"
                except Exception as exc:  # noqa: BLE001 - record sanitized error type for retry
                    self._store.mark_delivery(dedup_key, status="failed", error=type(exc).__name__)
                    webhook_status = "failed"

        email_status = self._notify_email(
            repo_id=repo_id,
            event_kind=event_kind,
            dedup_key=dedup_key,
            title=title,
            summary=summary,
            target=target,
        )
        if self.webhook_configured:
            return webhook_status
        return email_status if self.email_configured else "skipped_unconfigured"
