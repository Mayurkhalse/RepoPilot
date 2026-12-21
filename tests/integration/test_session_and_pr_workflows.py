"""Integration tests for session control, merge executor, action executor, and digest Lambda."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from core.ddb import ack_key
from core.errors import AuthorizationError
from core.models import (
    ActionProposal,
    Classification,
    Evidence,
    FileChange,
    ItemContext,
    MergeJob,
    PRFacts,
    RepoState,
)
from functions.action_executor.handler import execute_proposal
from functions.digest import handler as digest_mod
from functions.merge_executor.handler import execute_merge
from functions.session_control.handler import handle_slash_command, parse_slash_command
from plugins.output_guards.action_validator import ActionValidatorGuard
from plugins.output_guards.comment_filter import CommentFilterGuard


@pytest.mark.integration
def test_session_control_commands_and_permissions(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    assert parse_slash_command("just a normal comment") is None
    assert parse_slash_command("/unknown arg") is None

    # Status when inactive
    s0 = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday status",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert s0.handled and "inactive" in s0.message

    # Start session
    start = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday on until 2027-01-15",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert start.session_id is not None

    # Status when active
    s1 = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday status",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert "active" in s1.message and "2027-01-15" in s1.message

    # /approve writes SHA-bound ACK record
    app = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/approve",
        item_number=7,
        item_type="pr",
        head_sha="sha-head-7",
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert app.handled and app.command == "approve"
    ak, ask = ack_key("42", 7, "maintainer")
    ack_item = ddb_store.get_item(ak, ask)
    assert ack_item is not None and ack_item["head_sha"] == "sha-head-7"

    # /veto and /release record feedback events
    veto = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/veto",
        item_number=7,
        item_type="pr",
        head_sha="sha-head-7",
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert veto.handled and veto.command == "veto"

    rel = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/release",
        item_number=7,
        item_type="pr",
        head_sha=None,
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert rel.handled and rel.command == "release"

    # Unauthorized user fails closed
    with pytest.raises(AuthorizationError):
        handle_slash_command(
            repo_id="42",
            repo_full_name="org/repo",
            sender_login="random_user",
            comment_body="/holiday off",
            item_number=1,
            item_type="issue",
            head_sha=None,
            config=example_config,
            store=ddb_store,
            object_store=object_store,
            gh_read=fake_gh,
        )


@pytest.mark.integration
def test_merge_executor_all_safety_gates_and_explicit_approval(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    facts = PRFacts(
        number=5,
        base_sha="b0",
        head_sha="h1",
        files=[FileChange(filename="README.md", additions=2)],
        additions=2,
        trust_tier="trusted",
        guard_verdict="clean",
    )
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    job = MergeJob(
        job_id="j1",
        repo_id="42",
        pr_number=5,
        verified_sha="h1",
        veto_until=datetime.now(UTC),
    )

    # Inactive session
    assert (
        execute_merge(
            repo_full_name="org/repo",
            job=job,
            facts=facts,
            cls=cls,
            evidence=[],
            cfg=cfg,
            state=RepoState(session_active=False),
            gh_write=fake_gh,
        ).decision.rule
        == "session_inactive"
    )

    # Vetoed job
    vetoed_job = job.model_copy(update={"status": "vetoed"})
    assert (
        execute_merge(
            repo_full_name="org/repo",
            job=vetoed_job,
            facts=facts,
            cls=cls,
            evidence=[],
            cfg=cfg,
            state=RepoState(session_active=True),
            gh_write=fake_gh,
            store=ddb_store,
        ).decision.rule
        == "vetoed"
    )

    # Head SHA moved
    moved_facts = facts.model_copy(update={"head_sha": "h2-moved"})
    assert (
        execute_merge(
            repo_full_name="org/repo",
            job=job,
            facts=moved_facts,
            cls=cls,
            evidence=[],
            cfg=cfg,
            state=RepoState(session_active=True),
            gh_write=fake_gh,
            store=ddb_store,
        ).decision.rule
        == "sha_mismatch"
    )

    # Happy path with CI pass + persisted maintainer ACK on exact head SHA
    ak_pk, ak_sk = ack_key("42", 5, "maintainer")
    ddb_store.put_item(
        {
            "PK": ak_pk,
            "SK": ak_sk,
            "user": "maintainer",
            "head_sha": "h1",
            "at": "2026-01-01T00:00:00+00:00",
        }
    )
    res = execute_merge(
        repo_full_name="org/repo",
        job=job,
        facts=facts,
        cls=cls,
        evidence=[
            Evidence(kind="ci", status="pass", head_sha="h1"),
            Evidence(kind="maintainer_ack", status="pass", head_sha="h1"),
        ],
        cfg=cfg,
        state=RepoState(session_active=True),
        gh_write=fake_gh,
        store=ddb_store,
        require_explicit_approval=True,
    )
    assert res.merged is True and res.merge_commit_sha == "merged-5-h1"
    assert fake_gh.merges == [("org/repo", 5, "h1")]


@pytest.mark.integration
def test_action_executor_incident_halt_and_rate_limit(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.limits.comments_per_hour = 1
    ctx = ItemContext(repo_id="42", item_type="issue", number=10, verdict="clean")
    prop = ActionProposal(
        kind="comment", target="issue#10", payload={"body": "Hello there"}, source="test"
    )
    guards = [CommentFilterGuard(link_allowlist=["github.com/org/repo"]), ActionValidatorGuard()]

    # Level 2 halts writes
    halted = execute_proposal(
        prop,
        repo_full_name="org/repo",
        session_id="s1",
        ctx=ctx,
        config=cfg,
        output_guards=guards,
        store=ddb_store,
        gh_write=fake_gh,
        incident_level=2,
    )
    assert not halted.executed and halted.rule == "incident_halt"

    # First comment succeeds, second hits rate limit
    ok = execute_proposal(
        prop,
        repo_full_name="org/repo",
        session_id="s1",
        ctx=ctx,
        config=cfg,
        output_guards=guards,
        store=ddb_store,
        gh_write=fake_gh,
    )
    assert ok.executed is True
    capped = execute_proposal(
        prop,
        repo_full_name="org/repo",
        session_id="s1",
        ctx=ctx,
        config=cfg,
        output_guards=guards,
        store=ddb_store,
        gh_write=fake_gh,
    )
    assert not capped.executed and capped.rule == "rate_limit"


@pytest.mark.integration
def test_digest_lambda_handler_archives_to_s3(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any, object_store: Any
) -> None:
    monkeypatch.setattr("core.ddb.BotoDynamoDBStore", lambda *a, **kw: ddb_store)
    monkeypatch.setattr("core.s3.BotoS3Store", lambda *a, **kw: object_store)
    ddb_store.put_item(
        {
            "PK": "SESSION#s99",
            "SK": "EVT#01",
            "kind": "item_opened",
            "item_ref": "issue#1",
            "summary": "Opened issue",
        }
    )

    resp = digest_mod.lambda_handler(
        {
            "detail": {
                "repo_id": "42",
                "repo_full_name": "org/repo",
                "session_id": "s99",
                "date_label": "2027-01-02",
            }
        },
        None,
    )
    assert resp["ok"] is True and resp["event_count"] == 1
    md = object_store.get_text(resp["s3_key"])
    assert md is not None and "Welcome back digest" in md
