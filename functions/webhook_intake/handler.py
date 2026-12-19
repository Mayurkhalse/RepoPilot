"""GitHub App webhook intake Lambda (README §5.1).

Security invariants:
- Verify X-Hub-Signature-256 against the exact RAW request body using HMAC-SHA256
  and constant-time comparison BEFORE any JSON parsing.
- Deduplicate every delivery ID with a conditional DynamoDB PutItem (7-day TTL).
- Drop ordinary repository events when holiday mode is inactive.
- Publish accepted events to SQS FIFO with per-item ordering.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Protocol

from core.ddb import DynamoDBStore, active_session_key, delivery_key
from core.errors import ExternalServiceError
from core.ids import reset_correlation_id, set_correlation_id
from core.logging import get_logger, log_event

_logger = get_logger(__name__)

_DEDUPE_TTL_SECONDS = 7 * 24 * 3600

SUPPORTED_EVENTS = frozenset(
    {
        "issues",
        "issue_comment",
        "pull_request",
        "pull_request_review",
        "check_run",
        "check_suite",
        "workflow_run",
        "push",
        "installation",
        "installation_repositories",
    }
)

_SESSION_CONTROL_PREFIXES = ("/holiday", "/veto", "/approve", "/release")


class EventQueue(Protocol):
    def send_fifo(
        self,
        *,
        body: str,
        message_group_id: str,
        deduplication_id: str,
    ) -> str: ...


class BotoSQSFifoQueue:
    """Production SQS FIFO queue publisher using lazy-imported boto3."""

    def __init__(
        self,
        queue_url: str,
        *,
        region_name: str | None = None,
        endpoint_url: str | None = None,
        client: Any | None = None,
    ) -> None:
        if client is None:
            try:
                import boto3  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "boto3 is required for BotoSQSFifoQueue; install repopilot[aws]"
                ) from exc
            kwargs: dict[str, Any] = {}
            if region_name:
                kwargs["region_name"] = region_name
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            client = boto3.client("sqs", **kwargs)
        self._queue_url = queue_url
        self._client = client

    def send_fifo(
        self,
        *,
        body: str,
        message_group_id: str,
        deduplication_id: str,
    ) -> str:
        try:
            resp = self._client.send_message(
                QueueUrl=self._queue_url,
                MessageBody=body,
                MessageGroupId=message_group_id,
                MessageDeduplicationId=deduplication_id,
            )
            return str(resp.get("MessageId", ""))
        except Exception as exc:
            raise ExternalServiceError(f"SQS send_message failed: {exc}") from exc


class InMemorySQSFifoQueue:
    """In-memory SQS FIFO test adapter preserving order and deduplication IDs."""

    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []
        self._seen_dedup_ids: set[str] = set()

    def send_fifo(
        self,
        *,
        body: str,
        message_group_id: str,
        deduplication_id: str,
    ) -> str:
        if deduplication_id in self._seen_dedup_ids:
            return f"dedup-{deduplication_id}"
        self._seen_dedup_ids.add(deduplication_id)
        msg_id = f"msg-{len(self.messages) + 1}"
        self.messages.append(
            {
                "message_id": msg_id,
                "body": body,
                "message_group_id": message_group_id,
                "deduplication_id": deduplication_id,
            }
        )
        return msg_id


def verify_github_signature(raw_body: bytes, signature_header: str | None, secret: str) -> bool:
    """Verify GitHub X-Hub-Signature-256 over raw bytes using constant-time compare."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _get_header(headers: dict[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _extract_raw_body(event: dict[str, Any]) -> bytes:
    body = event.get("body")
    if body is None:
        return b""
    if isinstance(body, bytes):
        return body
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return str(body).encode("utf-8")


def _is_session_control_event(event_name: str, payload: dict[str, Any]) -> bool:
    if event_name in {"installation", "installation_repositories"}:
        return True
    if event_name != "issue_comment":
        return False
    if payload.get("action") != "created":
        return False
    comment_body = str((payload.get("comment") or {}).get("body") or "").strip().lower()
    return any(comment_body.startswith(prefix) for prefix in _SESSION_CONTROL_PREFIXES)


def _derive_group_id(repo_id: str, event_name: str, payload: dict[str, Any]) -> str:
    if "pull_request" in payload and isinstance(payload["pull_request"], dict):
        number = payload["pull_request"].get("number", 0)
        return f"{repo_id}#pr#{number}"
    if "issue" in payload and isinstance(payload["issue"], dict):
        issue = payload["issue"]
        item_type = "pr" if "pull_request" in issue else "issue"
        number = issue.get("number", 0)
        return f"{repo_id}#{item_type}#{number}"
    return f"{repo_id}#{event_name}#0"


def _response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


def handle_webhook(
    event: dict[str, Any],
    *,
    webhook_secret: str,
    store: DynamoDBStore,
    queue: EventQueue,
) -> dict[str, Any]:
    """Process an API Gateway HTTP API webhook event."""
    headers = event.get("headers") or {}
    delivery_id = _get_header(headers, "x-github-delivery") or ""
    event_name = _get_header(headers, "x-github-event") or ""
    signature = _get_header(headers, "x-hub-signature-256")

    token = set_correlation_id(delivery_id)
    try:
        raw_body = _extract_raw_body(event)

        # 1. Verify HMAC-SHA256 against the exact raw bytes
        if not verify_github_signature(raw_body, signature, webhook_secret):
            log_event(_logger, 30, "Rejected webhook with invalid signature", event_name=event_name)
            return _response(401, {"error": "invalid_signature"})

        if not delivery_id or not event_name:
            return _response(400, {"error": "missing_required_headers"})

        # 2. Decode JSON only AFTER signature verification
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _response(400, {"error": "malformed_json"})
        if not isinstance(payload, dict):
            return _response(400, {"error": "payload_must_be_object"})

        # 3. Ignore unsupported event types cleanly
        if event_name not in SUPPORTED_EVENTS:
            return _response(200, {"status": "ignored", "reason": "unsupported_event"})

        # 4. Conditional dedupe write (7-day TTL)
        pk, sk = delivery_key(delivery_id)
        inserted = store.put_item(
            {
                "PK": pk,
                "SK": sk,
                "event_name": event_name,
                "received_at": int(time.time()),
                "ttl": int(time.time()) + _DEDUPE_TTL_SECONDS,
            },
            if_not_exists=True,
        )
        if not inserted:
            log_event(_logger, 20, "Duplicate webhook delivery ignored", event_name=event_name)
            return _response(200, {"status": "duplicate"})

        # 5. Identify repo & check active holiday session
        repo_obj = payload.get("repository") or {}
        repo_id = str(repo_obj.get("id") or "")
        if not repo_id and event_name not in {"installation", "installation_repositories"}:
            return _response(400, {"error": "missing_repository_id"})

        is_control = _is_session_control_event(event_name, payload)
        if repo_id and not is_control:
            sess_pk, sess_sk = active_session_key(repo_id)
            active = store.get_item(sess_pk, sess_sk, consistent_read=True)
            if not active:
                log_event(
                    _logger,
                    20,
                    "Dropped non-control event because holiday mode is inactive",
                    repo_id=repo_id,
                    event_name=event_name,
                )
                return _response(200, {"status": "dropped", "reason": "session_inactive"})

        # 6. Publish to SQS FIFO with per-item ordering
        group_id = _derive_group_id(repo_id or "global", event_name, payload)
        envelope = {
            "delivery_id": delivery_id,
            "event_name": event_name,
            "payload": payload,
            "is_control": is_control,
        }
        message_id = queue.send_fifo(
            body=json.dumps(envelope),
            message_group_id=group_id,
            deduplication_id=delivery_id,
        )
        log_event(
            _logger,
            20,
            "Webhook queued for processing",
            repo_id=repo_id,
            event_name=event_name,
            group_id=group_id,
            message_id=message_id,
        )
        return _response(202, {"status": "accepted", "message_id": message_id})
    finally:
        reset_correlation_id(token)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point for API Gateway HTTP API POST /webhooks/github."""
    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore
    from core.secrets import get_secret_string

    settings = RuntimeSettings()
    if not settings.sqs_queue_url:
        log_event(_logger, 40, "Missing REPOPILOT_SQS_QUEUE_URL configuration")
        return _response(500, {"error": "server_misconfigured"})

    try:
        webhook_secret = get_secret_string(
            settings.github_webhook_secret_name,
            region_name=settings.aws_region,
            endpoint_url=settings.aws_endpoint_url,
        )
    except ExternalServiceError as exc:
        log_event(_logger, 40, "Failed to load webhook secret", error=str(exc))
        return _response(500, {"error": "secret_unavailable"})

    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    queue = BotoSQSFifoQueue(
        settings.sqs_queue_url,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    return handle_webhook(event, webhook_secret=webhook_secret, store=store, queue=queue)
