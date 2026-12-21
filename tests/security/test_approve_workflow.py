"""Focused security tests for `/approve` PR head SHA persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from core.ddb import InMemoryDynamoDBStore, ack_key
from core.errors import AuthorizationError, ExternalServiceError
from core.github_client import GitHubRESTClient
from core.models import (
    ActionProposal,
    Classification,
    Evidence,
    FileChange,
    MergeJob,
    PRFacts,
    RepoState,
)
from functions.merge_executor.handler import execute_merge
from functions.session_control.handler import handle_slash_command, lambda_handler
from plugins.actions.merge import MergeAction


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


def _merge_inputs(example_config: Any, *, head_sha: str = "sha-ok") -> dict[str, Any]:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    return {
        "repo_full_name": "org/repo",
        "job": MergeJob(
            job_id="j1",
            repo_id="42",
            pr_number=9,
            verified_sha=head_sha,
            veto_until=datetime.now(UTC),
        ),
        "facts": PRFacts(
            number=9,
            base_sha="base-0",
            head_sha=head_sha,
            files=[FileChange(filename="README.md", additions=2)],
            additions=2,
            trust_tier="trusted",
            guard_verdict="clean",
        ),
        "cls": Classification(type="docs", size_tier="xs", risk_level="low"),
        "cfg": cfg,
        "state": RepoState(session_active=True),
    }


@pytest.mark.security
def test_execute_merge_blocks_when_maintainer_ack_missing(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-ok")],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.allowed is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
def test_execute_merge_blocks_when_maintainer_ack_is_for_older_sha(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-new")
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[
            Evidence(kind="ci", status="pass", head_sha="sha-new"),
            Evidence(kind="maintainer_ack", status="pass", head_sha="sha-old"),
        ],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.allowed is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
def test_execute_merge_blocks_when_maintainer_ack_status_is_fail(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[
            Evidence(kind="ci", status="pass", head_sha="sha-ok"),
            Evidence(kind="maintainer_ack", status="fail", head_sha="sha-ok"),
        ],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.allowed is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize("payload_override", [False, True, None])
def test_merge_action_ignores_payload_require_explicit_approval_override(
    example_config: Any,
    ddb_store: Any,
    fake_gh: Any,
    payload_override: bool | None,
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    payload: dict[str, Any] = {
        "repo_full_name": inputs["repo_full_name"],
        "job": inputs["job"],
        "facts": inputs["facts"],
        "classification": inputs["cls"],
        "evidence": [Evidence(kind="ci", status="pass", head_sha="sha-ok")],
        "config": inputs["cfg"],
        "state": inputs["state"],
    }
    if payload_override is not None:
        payload["require_explicit_approval"] = payload_override
    proposal = ActionProposal(
        kind="merge",
        target="pr#9",
        payload=payload,
        source="untrusted",
    )
    result = MergeAction(store=ddb_store).execute(proposal, fake_gh)
    assert result.executed is False
    assert result.allowed is False
    assert result.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize("payload_override", [False, True, None])
def test_merge_action_honors_trusted_constructor_approval_setting(
    example_config: Any,
    ddb_store: Any,
    fake_gh: Any,
    payload_override: bool | None,
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    payload: dict[str, Any] = {
        "repo_full_name": inputs["repo_full_name"],
        "job": inputs["job"],
        "facts": inputs["facts"],
        "classification": inputs["cls"],
        "evidence": [Evidence(kind="ci", status="pass", head_sha="sha-ok")],
        "config": inputs["cfg"],
        "state": inputs["state"],
    }
    if payload_override is not None:
        payload["require_explicit_approval"] = payload_override
    proposal = ActionProposal(
        kind="merge",
        target="pr#9",
        payload=payload,
        source="trusted",
    )
    result = MergeAction(store=ddb_store, require_explicit_approval=False).execute(
        proposal, fake_gh
    )
    assert result.executed is True
    assert result.allowed is True
    assert result.rule == "eligible"
    assert fake_gh.merges == [("org/repo", 9, "sha-ok")]


@pytest.mark.security
def test_execute_merge_rejects_fabricated_evidence_without_persisted_ack(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[
            Evidence(kind="ci", status="pass", head_sha="sha-ok"),
            Evidence(kind="maintainer_ack", status="pass", head_sha="sha-ok"),
        ],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.allowed is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
def test_execute_merge_rejects_persisted_ack_for_older_sha(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-new")
    pk, sk = ack_key("42", 9, "alice")
    ddb_store.put_item(
        {"PK": pk, "SK": sk, "user": "alice", "head_sha": "sha-old", "at": "2026-01-01T00:00:00Z"}
    )
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-new")],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
def test_execute_merge_accepts_matching_persisted_ack_and_multi_maintainer_acks(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-new")
    alice_pk, alice_sk = ack_key("42", 9, "alice")
    bob_pk, bob_sk = ack_key("42", 9, "bob")
    ddb_store.put_item(
        {"PK": alice_pk, "SK": alice_sk, "user": "alice", "head_sha": "sha-old", "at": "t1"}
    )
    ddb_store.put_item(
        {"PK": bob_pk, "SK": bob_sk, "user": "bob", "head_sha": "sha-new", "at": "t2"}
    )
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-new")],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is True
    assert res.decision.allowed is True
    assert fake_gh.merges == [("org/repo", 9, "sha-new")]


@pytest.mark.security
@pytest.mark.parametrize("bad_user", ["", "   ", None])
def test_execute_merge_rejects_persisted_ack_with_missing_or_empty_user(
    example_config: Any, ddb_store: Any, fake_gh: Any, bad_user: str | None
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    pk, sk = ack_key("42", 9, "anon")
    row: dict[str, Any] = {"PK": pk, "SK": sk, "head_sha": "sha-ok", "at": "t1"}
    if bad_user is not None:
        row["user"] = bad_user
    ddb_store.put_item(row)
    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-ok")],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.rule == "explicit_approval_required"
    assert fake_gh.merges == []


@pytest.mark.security
def test_execute_merge_fails_closed_on_ack_query_exception_and_uses_consistent_read(
    example_config: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config, head_sha="sha-ok")
    seen_calls: list[tuple[str, str, bool]] = []

    class _FailQueryStore(InMemoryDynamoDBStore):
        def query_prefix(
            self, pk: str, sk_prefix: str, *, consistent_read: bool = False
        ) -> list[dict[str, Any]]:
            seen_calls.append((pk, sk_prefix, consistent_read))
            raise RuntimeError("ddb query outage")

    res = execute_merge(
        repo_full_name=inputs["repo_full_name"],
        job=inputs["job"],
        facts=inputs["facts"],
        cls=inputs["cls"],
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-ok")],
        cfg=inputs["cfg"],
        state=inputs["state"],
        gh_write=fake_gh,
        store=_FailQueryStore(),
        require_explicit_approval=True,
    )
    assert res.merged is False
    assert res.decision.rule == "store_read_failed"
    assert seen_calls == [("ITEM#42#PR#9", "ACK#", True)]
    assert fake_gh.merges == []


@pytest.mark.unit
def test_boto_query_prefix_passes_consistent_read_across_pages() -> None:
    from core.ddb import BotoDynamoDBStore

    calls: list[dict[str, Any]] = []

    class _FakeTable:
        def query(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            if len(calls) == 1:
                return {"Items": [{"PK": "p", "SK": "ACK#a"}], "LastEvaluatedKey": {"PK": "p"}}
            return {"Items": [{"PK": "p", "SK": "ACK#b"}]}

    class _FakeResource:
        def Table(self, name: str) -> _FakeTable:
            return _FakeTable()

    store = BotoDynamoDBStore("tbl", resource=_FakeResource())
    items = store.query_prefix("p", "ACK#", consistent_read=True)
    assert len(items) == 2
    assert len(calls) == 2
    assert calls[0]["ConsistentRead"] is True
    assert calls[1]["ConsistentRead"] is True
