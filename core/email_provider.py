"""Optional email notification provider abstraction (F7 / F22).

Preferred initial provider: Resend (https://api.resend.com/emails).
Disabled by default unless `EMAIL_NOTIFICATIONS_ENABLED=true` AND credentials/addresses
are explicitly configured. Never logs API keys, authorization headers, or email bodies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass(frozen=True)
class EmailDeliveryResult:
    sent: bool
    status: str  # sent | skipped_* | retryable_failed | permanent_failed
    provider: str
    message_id: str | None = None
    error: str | None = None
    retryable: bool = False
    http_status: int | None = None


class EmailProvider(Protocol):
    provider_name: str

    def send_email(
        self,
        *,
        to_address: str,
        subject: str,
        text_body: str,
        idempotency_key: str = "",
    ) -> EmailDeliveryResult: ...


class NoopEmailProvider:
    """Safe default when email notifications are disabled or unconfigured."""

    provider_name = "noop"

    def send_email(
        self,
        *,
        to_address: str,
        subject: str,
        text_body: str,
        idempotency_key: str = "",
    ) -> EmailDeliveryResult:
        del to_address, subject, text_body, idempotency_key
        return EmailDeliveryResult(
            sent=False,
            status="skipped_disabled",
            provider=self.provider_name,
            retryable=False,
        )


class ResendEmailProvider:
    """Bounded HTTPS email delivery via Resend API with idempotency support.

    Delivery guarantee: at-least-once from RepoPilot's perspective, deduplicated
    by Resend's ``Idempotency-Key`` header for ambiguous retries within the
    provider's idempotency window.
    """

    provider_name = "resend"

    def __init__(
        self,
        *,
        api_key: str,
        from_address: str,
        enabled: bool = False,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._from = (from_address or "").strip()
        self._enabled = bool(enabled)
        self._timeout = max(1.0, min(30.0, float(timeout_seconds)))
        self._transport = transport

    def send_email(
        self,
        *,
        to_address: str,
        subject: str,
        text_body: str,
        idempotency_key: str = "",
    ) -> EmailDeliveryResult:
        if not self._enabled:
            return EmailDeliveryResult(
                sent=False,
                status="skipped_disabled",
                provider=self.provider_name,
                retryable=False,
            )
        to_clean = (to_address or "").strip()
        if not self._api_key or not self._from or not to_clean:
            return EmailDeliveryResult(
                sent=False,
                status="skipped_unconfigured",
                provider=self.provider_name,
                retryable=False,
            )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key[:200]
        payload = {
            "from": self._from,
            "to": [to_clean],
            "subject": subject[:200],
            "text": text_body[:50_000],
        }
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post("https://api.resend.com/emails", headers=headers, json=payload)
            if resp.status_code == 429 or resp.status_code >= 500:
                return EmailDeliveryResult(
                    sent=False,
                    status="retryable_failed",
                    provider=self.provider_name,
                    error=f"resend_http_{resp.status_code}",
                    retryable=True,
                    http_status=resp.status_code,
                )
            if resp.status_code >= 400:
                return EmailDeliveryResult(
                    sent=False,
                    status="permanent_failed",
                    provider=self.provider_name,
                    error=f"resend_http_{resp.status_code}",
                    retryable=False,
                    http_status=resp.status_code,
                )
            data = resp.json() if resp.content else {}
            msg_id = str(data.get("id") or "") if isinstance(data, dict) else ""
            return EmailDeliveryResult(
                sent=True,
                status="sent",
                provider=self.provider_name,
                message_id=msg_id or None,
                retryable=False,
                http_status=resp.status_code,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return EmailDeliveryResult(
                sent=False,
                status="retryable_failed",
                provider=self.provider_name,
                error=type(exc).__name__,
                retryable=True,
            )
        except Exception as exc:  # noqa: BLE001 - return sanitized error name without leaking keys
            return EmailDeliveryResult(
                sent=False,
                status="retryable_failed",
                provider=self.provider_name,
                error=type(exc).__name__,
                retryable=True,
            )
