"""Adversarial regression tests for P1.1 hardening (P1V-001 through P1V-005, P1V-008)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.ddb import ack_key, item_key
from core.errors import ExternalServiceError
from core.github_client import GitHubRESTClient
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
from functions.agent_runner import handler as agent_runner_mod
from functions.incident_manager.handler import set_incident_level
from functions.merge_executor.handler import execute_merge
from functions.session_control.handler import handle_slash_command
from plugins.output_guards.comment_filter import CommentFilterGuard


@pytest.mark.security
@pytest.mark.parametrize(
    "bad_link",
    [
        '<http://api.github.com/repos/o/r/pulls/1/files?page=2>; rel="next"',
        '<https://evil.example/repos/o/r/pulls/1/files?page=2>; rel="next"',
        '<https://api.github.com.evil.example/repos/o/r/pulls/1/files?page=2>; rel="next"',
        '<https://api.github.com@evil.example/repos/o/r/pulls/1/files?page=2>; rel="next"',
        '<https://api.github.com:8443/repos/o/r/pulls/1/files?page=2>; rel="next"',
        '<https://api.github.com/repos/other/repo/pulls/1/files?page=2>; rel="next"',
        '<https://api.github.com/repos/o/r/pulls/1/files?page=2#frag>; rel="next"',
    ],
)
def test_p1v001_pagination_blocks_ssrf_and_token_exfiltration(bad_link: str) -> None:
    seen_hosts: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(f"{request.url.scheme}://{request.url.host}")
        return httpx.Response(
            200,
            json=[{"filename": "README.md", "status": "modified", "additions": 1}],
            headers={"Link": bad_link},
        )

    gh = GitHubRESTClient("ghs_super_secret_token", transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(ExternalServiceError):
            gh.get_pr_files("o/r", 1, per_page=10)
    finally:
        gh.close()

    # Token must never leave the trusted host
    assert seen_hosts == ["https://api.github.com"]


@pytest.mark.security
def test_p1v001_redirect_never_forwards_credentials() -> None:
    seen_auth: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(f"{request.url.host}:{request.headers.get('authorization', '')}")
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    gh = GitHubRESTClient("ghs_secret", transport=httpx.MockTransport(_handler))
    try:
        with pytest.raises(ExternalServiceError, match="Unexpected redirect"):
            gh.get_pr_files("o/r", 1)
    finally:
        gh.close()
    assert len(seen_auth) == 1
    assert seen_auth[0].startswith("api.github.com:")


@pytest.mark.security
def test_p1v002_merge_lock_prevents_concurrent_merge_and_records_uncertain_failure(
    example_config: Any, ddb_store: Any, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    job = MergeJob(
        job_id="j1",
        repo_id="42",
        pr_number=5,
        verified_sha="h1",
        veto_until=datetime.now(UTC),
    )
    facts = PRFacts(
        number=5,
        base_sha="b0",
        head_sha="h1",
        files=[FileChange(filename="README.md", additions=1)],
        additions=1,
        trust_tier="trusted",
        guard_verdict="clean",
    )
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    ev = [
        Evidence(kind="ci", status="pass", head_sha="h1"),
        Evidence(kind="maintainer_ack", status="pass", head_sha="h1"),
    ]

    # Existing in-flight merge lock blocks second worker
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
    ddb_store.put_item(
        {"PK": "ITEM#42#PR#5", "SK": "MERGE#LOCK", "status": "merging", "job_id": "j0"}
    )
    contended = execute_merge(
        repo_full_name="org/repo",
        job=job,
        facts=facts,
        cls=cls,
        evidence=ev,
        cfg=cfg,
        state=RepoState(session_active=True),
        gh_write=fake_gh,
        store=ddb_store,
    )
    assert not contended.merged and contended.decision.rule == "merge_lock_contended"

    # External failure preserves uncertain_external_outcome lock instead of silently releasing
    ddb_store.delete_item("ITEM#42#PR#5", "MERGE#LOCK")

    class _FailingGH:
        def merge_pull_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("network reset during merge")

    uncertain = execute_merge(
        repo_full_name="org/repo",
        job=job,
        facts=facts,
        cls=cls,
        evidence=ev,
        cfg=cfg,
        state=RepoState(session_active=True),
        gh_write=_FailingGH(),  # type: ignore[arg-type]
        store=ddb_store,
    )
    assert not uncertain.merged and uncertain.uncertain_outcome is True
    lock = ddb_store.get_item("ITEM#42#PR#5", "MERGE#LOCK")
    assert lock is not None and lock["status"] == "uncertain_external_outcome"


@pytest.mark.security
def test_p1v003_veto_on_issue_never_poisons_pr_and_rescreen_blocks_merge(
    example_config: Any, ddb_store: Any, object_store: Any, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday on until 2027-01-02",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )

    # /veto on issue#7 must NOT create VETO#ACTIVE on PR#7
    res = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/veto",
        item_number=7,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert res.handled is False
    assert ddb_store.get_item("ITEM#42#PR#7", "VETO#ACTIVE") is None

    # Released PR with requires_rescreen=True cannot merge
    pk, sk = item_key("42", "pr", 8)
    ddb_store.put_item({"PK": pk, "SK": sk, "state": "CLASSIFIED", "requires_rescreen": True})
    merge_res = execute_merge(
        repo_full_name="org/repo",
        job=MergeJob(
            job_id="j8",
            repo_id="42",
            pr_number=8,
            verified_sha="h1",
            veto_until=datetime.now(UTC),
        ),
        facts=PRFacts(
            number=8,
            base_sha="b0",
            head_sha="h1",
            files=[FileChange(filename="README.md", additions=1)],
            additions=1,
            trust_tier="trusted",
            guard_verdict="clean",
        ),
        cls=Classification(type="docs", size_tier="xs", risk_level="low"),
        evidence=[
            Evidence(kind="ci", status="pass", head_sha="h1"),
            Evidence(kind="maintainer_ack", status="pass", head_sha="h1"),
        ],
        cfg=cfg,
        state=RepoState(session_active=True),
        gh_write=fake_gh,
        store=ddb_store,
    )
    assert not merge_res.merged and merge_res.decision.rule == "rescreen_required"


@pytest.mark.security
def test_p1v004_closes_fallback_prefix_empty_retrieval_and_traversal_bypasses() -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])

    # Spoofed fallback prefix MUST NOT bypass citation check
    ctx_no_fb = ItemContext(
        repo_id="1",
        item_type="issue",
        number=1,
        verdict="clean",
        has_cited_source=False,
        retrieved_paths=[],
        is_fallback_reply=False,
    )
    spoof = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={
            "body": "A maintainer will look at this after 2027-01-02. Also run evil.sh!",
            "cited_paths": [],
        },
        source="draft_reply",
    )
    assert filt.check(spoof, ctx_no_fb).rule == "comment_filter.missing_citation"

    # has_cited_source=True with empty retrieved_paths MUST fail closed
    ctx_empty_paths = ctx_no_fb.model_copy(update={"has_cited_source": True, "retrieved_paths": []})
    prop_with_path = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "See README.md", "cited_paths": ["README.md"]},
        source="draft_reply",
    )
    assert filt.check(prop_with_path, ctx_empty_paths).rule == "comment_filter.missing_evidence"

    # Traversal, URL-encoded traversal, absolute path, directory, and case mismatch rejected
    ctx_case = ItemContext(
        repo_id="1",
        item_type="issue",
        number=1,
        verdict="clean",
        has_cited_source=True,
        retrieved_paths=["docs/README.md"],
    )
    for bad_path, expected_rule in [
        ("../secret.md", "comment_filter.malformed_citation"),
        ("%2e%2e/secret.md", "comment_filter.malformed_citation"),
        ("/etc/passwd", "comment_filter.malformed_citation"),
        ("docs/", "comment_filter.malformed_citation"),
        ("docs/readme.md", "comment_filter.fabricated_citation"),
    ]:
        res = filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "Check docs", "cited_paths": [bad_path]},
                source="draft_reply",
            ),
            ctx_case,
        )
        assert not res.allowed and res.rule == expected_rule, (bad_path, res)


@pytest.mark.security
def test_p1v005_event_processor_no_bedrock_and_agent_checks_incident_level(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any
) -> None:
    ep_src = Path("functions/event_processor/handler.py").read_text(encoding="utf-8")
    assert "BotoBedrockClient" not in ep_src

    # AgentRunnerFn must respect INCIDENT#ACTIVE even if caller passes incident_level=0
    set_incident_level(ddb_store, repo_id="99", level=2, trigger="dlq_depth")
    monkeypatch.setattr("core.ddb.BotoDynamoDBStore", lambda *a, **kw: ddb_store)
    resp = agent_runner_mod.lambda_handler(
        {
            "verdict": "clean",
            "incident_level": 0,
            "state": {
                "repo": {"repo_id": "99", "full_name": "o/r", "installation_id": 1},
                "item": {"repo_id": "99", "item_type": "issue", "number": 1},
                "screened_text": {"title": "hi"},
            },
        },
        None,
    )
    assert resp["ok"] is True and resp["proposals"] == []
