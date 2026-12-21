"""Focused security tests for `/approve` PR head SHA persistence."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest

from core.ddb import InMemoryDynamoDBStore, ack_key
from core.errors import AuthorizationError, ExternalServiceError
from core.github_client import GitHubRESTClient
from functions.session_control.handler import handle_slash_command, lambda_handler


def _start_session(cfg: Any, store: InMemoryDynamoDBStore, object_store: Any, gh: Any) -> str:
    res = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday on until 2027-01-10",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=object_store,
        gh_read=gh,
    )
    assert res.handled is True and res.session_id is not None
    return res.session_id


@pytest.mark.security
def test_approve_fetches_live_head_sha_and_persists_ack_without_merging(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    session_id = _start_session(example_config, ddb_store, object_store, fake_gh)
    fake_gh._pull_requests[7] = {"number": 7, "head": {"sha": "abc12345deadbeef"}}

    res = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=7,
        item_type="pr",
        head_sha=None,  # real GitHub issue_comment payloads omit head_sha
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert res.handled is True
    assert "abc12345" in res.message
    a_pk, a_sk = ack_key("42", 7, "maintainer")
    ack = ddb_store.get_item(a_pk, a_sk)
    assert ack is not None
    assert ack["user"] == "maintainer"
    assert ack["head_sha"] == "abc12345deadbeef"
    assert fake_gh.merges == []

    events = ddb_store.query_prefix(f"SESSION#{session_id}", "EVT#")
    assert any(
        e.get("decision") == "maintainer_ack" and e.get("item_ref") == "pr#7" for e in events
    )


@pytest.mark.security
def test_approve_rejects_ordinary_issue_and_invalid_pr_number(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    _start_session(example_config, ddb_store, object_store, fake_gh)

    res = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=5,
        item_type="issue",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert res.handled is False
    assert "only valid on pull requests" in res.message
    a_pk, a_sk = ack_key("42", 5, "maintainer")
    assert ddb_store.get_item(a_pk, a_sk) is None


@pytest.mark.security
def test_approve_fails_closed_on_missing_pr_mismatch_empty_sha_and_stale_sha(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    _start_session(example_config, ddb_store, object_store, fake_gh)

    class _ErrorGH:
        def get_user_permission(self, full_name: str, username: str) -> str:
            return "admin"

        def get_pull_request(self, full_name: str, number: int) -> dict[str, Any]:
            raise ExternalServiceError("404 Not Found")

        def get_issue(self, full_name: str, number: int) -> dict[str, Any]:
            return {}

        def get_pr_files(self, full_name: str, number: int) -> list[Any]:
            return []

        def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
            return "pass"

    missing = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=8,
        item_type="pr",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=_ErrorGH(),
    )
    assert missing.handled is False
    assert ddb_store.get_item(*ack_key("42", 8, "maintainer")) is None

    # Mismatched PR number
    fake_gh._pull_requests[9] = {"number": 999, "head": {"sha": "abc"}}
    mismatch = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=9,
        item_type="pr",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert mismatch.handled is False
    assert ddb_store.get_item(*ack_key("42", 9, "maintainer")) is None

    # Empty head SHA
    fake_gh._pull_requests[10] = {"number": 10, "head": {"sha": ""}}
    empty_sha = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=10,
        item_type="pr",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert empty_sha.handled is False
    assert ddb_store.get_item(*ack_key("42", 10, "maintainer")) is None

    # Stale caller-supplied SHA rejected
    fake_gh._pull_requests[11] = {"number": 11, "head": {"sha": "new-sha-9999"}}
    stale = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=11,
        item_type="pr",
        head_sha="old-sha-1111",
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert stale.handled is False
    assert "Stale approval rejected" in stale.message
    assert ddb_store.get_item(*ack_key("42", 11, "maintainer")) is None


@pytest.mark.security
def test_approve_denies_unauthorized_user(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    _start_session(example_config, ddb_store, object_store, fake_gh)
    fake_gh._permissions["outsider"] = "read"
    with pytest.raises(AuthorizationError):
        handle_slash_command(
            repo_id="42",
            repo_full_name="org/repo",
            sender_login="outsider",
            comment_body="/approve",
            item_number=12,
            item_type="pr",
            head_sha=None,
            config=example_config,
            store=ddb_store,
            object_store=object_store,
            gh_read=fake_gh,
        )
    assert ddb_store.get_item(*ack_key("42", 12, "outsider")) is None


@pytest.mark.unit
def test_github_rest_client_get_pull_request_and_lambda_token_permissions(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    seen_paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"number": 7, "head": {"sha": "deadbeef"}})

    client = GitHubRESTClient("tok", transport=httpx.MockTransport(_handler))
    try:
        pr = client.get_pull_request("org/repo", 7)
    finally:
        client.close()
    assert pr == {"number": 7, "head": {"sha": "deadbeef"}}
    assert seen_paths == ["/repos/org/repo/pulls/7"]

    # Confirm SessionControlFn mints strictly metadata:read + pull_requests:read
    captured_perms: list[dict[str, str]] = []
    ddb_store.put_item({"PK": "REPO#42", "SK": "META", "repo_id": "42", "installation_id": 77})
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")

    def _fake_mint(app_id: str, key: str, inst_id: int, *, permissions: dict[str, str]) -> str:
        captured_perms.append(permissions)
        return "ghs_tok"

    fake_gh.close = lambda: None
    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=ddb_store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch("core.github_client.mint_installation_token", side_effect=_fake_mint),
        patch("core.github_client.GitHubRESTClient", return_value=fake_gh),
    ):
        resp = lambda_handler(
            {
                "repo_id": "42",
                "repo_full_name": "org/repo",
                "installation_id": 77,
                "sender_login": "maintainer",
                "comment_body": "/holiday status",
                "item_number": 1,
                "item_type": "issue",
            },
            None,
        )
    assert resp["ok"] is True
    assert captured_perms == [{"metadata": "read", "pull_requests": "read"}]
