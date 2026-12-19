"""Security tests for webhook intake, deduplication, and slash-command auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from core.config import load_config
from core.ddb import InMemoryDynamoDBStore, active_session_key
from core.errors import AuthorizationError
from core.models import FileChange
from core.s3 import InMemoryObjectStore
from functions.event_processor.handler import (
    extract_untrusted_fields,
    normalise_webhook_event,
)
from functions.session_control.handler import handle_slash_command
from functions.webhook_intake.handler import InMemorySQSFifoQueue, handle_webhook

_SECRET = "test-webhook-secret-xyz"  # noqa: S105


def _sign(body: bytes, secret: str = _SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class _FakeGHRead:
    def __init__(self, perms: dict[str, str]) -> None:
        self._perms = perms

    def get_issue(self, full_name: str, number: int) -> dict[str, object]:
        return {"number": number, "title": "Test"}

    def get_pr_files(self, full_name: str, number: int) -> list[FileChange]:
        return []

    def get_user_permission(self, full_name: str, username: str) -> str:
        return self._perms.get(username, "none")

    def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
        return "pass"


def _issue_payload(repo_id: int = 42, number: int = 7) -> dict[str, object]:
    return {
        "action": "opened",
        "repository": {"id": repo_id, "full_name": "org/repo", "default_branch": "main"},
        "installation": {"id": 999},
        "sender": {"login": "alice"},
        "issue": {
            "number": number,
            "title": "Bug report",
            "body": "App crashes on start",
            "author_association": "NONE",
            "user": {"login": "alice"},
        },
    }


@pytest.mark.security
def test_webhook_rejects_forged_signature() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    raw = json.dumps(_issue_payload()).encode()

    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issues",
                "X-GitHub-Delivery": "del-1",
                "X-Hub-Signature-256": _sign(raw, secret="wrong-secret"),  # noqa: S106
            },
            "body": raw.decode(),
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 401
    assert queue.messages == []


@pytest.mark.security
def test_webhook_rejects_missing_signature() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    raw = json.dumps(_issue_payload())

    resp = handle_webhook(
        {
            "headers": {"X-GitHub-Event": "issues", "X-GitHub-Delivery": "del-2"},
            "body": raw,
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 401


@pytest.mark.security
def test_webhook_verifies_raw_whitespace_and_base64() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    pk, sk = active_session_key("42")
    store.put_item({"PK": pk, "SK": sk, "session_id": "s1"})

    # Exact raw bytes with non-canonical whitespace
    raw = (
        b'{\n  "action": "opened", "repository": {"id": 42, "full_name": "org/repo"}, '
        b'"issue": {"number": 7}\n}'
    )
    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issues",
                "X-GitHub-Delivery": "del-b64",
                "X-Hub-Signature-256": _sign(raw),
            },
            "body": base64.b64encode(raw).decode(),
            "isBase64Encoded": True,
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 202
    assert len(queue.messages) == 1
    assert queue.messages[0]["message_group_id"] == "42#issue#7"


@pytest.mark.security
def test_webhook_deduplicates_repeated_delivery() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    pk, sk = active_session_key("42")
    store.put_item({"PK": pk, "SK": sk, "session_id": "s1"})
    raw = json.dumps(_issue_payload()).encode()
    event = {
        "headers": {
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "del-dup-1",
            "X-Hub-Signature-256": _sign(raw),
        },
        "body": raw.decode(),
    }

    r1 = handle_webhook(event, webhook_secret=_SECRET, store=store, queue=queue)
    r2 = handle_webhook(event, webhook_secret=_SECRET, store=store, queue=queue)
    assert r1["statusCode"] == 202
    assert r2["statusCode"] == 200
    assert json.loads(r2["body"])["status"] == "duplicate"
    assert len(queue.messages) == 1


@pytest.mark.security
def test_webhook_rejects_malformed_json_after_valid_sig() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    raw = b"{not valid json"
    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issues",
                "X-GitHub-Delivery": "del-bad-json",
                "X-Hub-Signature-256": _sign(raw),
            },
            "body": raw.decode(),
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 400


@pytest.mark.security
def test_webhook_drops_ordinary_event_when_session_inactive() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    raw = json.dumps(_issue_payload()).encode()
    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issues",
                "X-GitHub-Delivery": "del-inactive",
                "X-Hub-Signature-256": _sign(raw),
            },
            "body": raw.decode(),
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["reason"] == "session_inactive"
    assert queue.messages == []


@pytest.mark.security
def test_webhook_accepts_slash_command_when_session_inactive() -> None:
    store = InMemoryDynamoDBStore()
    queue = InMemorySQSFifoQueue()
    payload = {
        "action": "created",
        "repository": {"id": 42, "full_name": "org/repo"},
        "issue": {"number": 1},
        "comment": {"body": "/holiday on until 2027-01-05"},
    }
    raw = json.dumps(payload).encode()
    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issue_comment",
                "X-GitHub-Delivery": "del-ctrl",
                "X-Hub-Signature-256": _sign(raw),
            },
            "body": raw.decode(),
        },
        webhook_secret=_SECRET,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 202
    assert len(queue.messages) == 1


@pytest.mark.security
def test_slash_command_rejects_non_maintainer() -> None:
    cfg = load_config("holiday-mode.example.yml")
    store = InMemoryDynamoDBStore()
    s3 = InMemoryObjectStore()
    gh = _FakeGHRead(perms={"evil_user": "read"})

    with pytest.raises(AuthorizationError):
        handle_slash_command(
            repo_id="42",
            repo_full_name="org/repo",
            sender_login="evil_user",
            comment_body="/holiday off",
            item_number=1,
            item_type="issue",
            head_sha=None,
            config=cfg,
            store=store,
            object_store=s3,
            gh_read=gh,
        )


@pytest.mark.unit
def test_slash_command_starts_and_stops_session() -> None:
    cfg = load_config("holiday-mode.example.yml")
    store = InMemoryDynamoDBStore()
    s3 = InMemoryObjectStore()
    gh = _FakeGHRead(perms={"maintainer": "admin"})

    start = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday on until 2027-01-10",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=s3,
        gh_read=gh,
    )
    assert start.handled and start.session_id is not None
    assert s3.get_text(f"config-snapshots/42/{start.session_id}.json") is not None

    stop = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday off",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=s3,
        gh_read=gh,
    )
    assert stop.handled and stop.command == "holiday_off"


@pytest.mark.unit
def test_event_processor_normalisation() -> None:
    ev = normalise_webhook_event(
        {
            "delivery_id": "d1",
            "event_name": "issues",
            "payload": _issue_payload(),
        }
    )
    assert ev.item is not None and ev.item.number == 7
    fields = extract_untrusted_fields(ev)
    assert "title" in fields and "body" in fields
