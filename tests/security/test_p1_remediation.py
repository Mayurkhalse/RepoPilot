"""P1 regression & security tests for SEC-002, SEC-003, SEC-004, and SEC-008."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from core.ddb import item_key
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
from core.policy import decide_merge
from core.pr_state import PRLifecycleState
from functions.merge_executor.handler import execute_merge
from functions.session_control.handler import handle_slash_command
from plugins.classifiers.rule_based import RuleBasedClassifier
from plugins.output_guards.comment_filter import CommentFilterGuard
from scripts.validate_infra import _CFNSafeLoader, validate_template


def _file_entries(prefix: str, count: int) -> list[dict[str, Any]]:
    return [
        {"filename": f"docs/{prefix}_{i}.md", "status": "modified", "additions": 1, "deletions": 0}
        for i in range(count)
    ]


@pytest.mark.security
def test_get_pr_files_paginates_and_catches_protected_file_on_page_two(
    example_config: Any,
) -> None:
    page1 = _file_entries("p1", 30)
    page2 = [{"filename": ".github/workflows/ci.yml", "status": "modified", "additions": 1}]

    def _handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        if page == "1":
            return httpx.Response(
                200,
                json=page1,
                headers={
                    "Link": '<https://api.github.com/repos/o/r/pulls/9/files?page=2>; rel="next"'
                },
            )
        if page == "2":
            return httpx.Response(200, json=page2)
        return httpx.Response(200, json=[])

    gh = GitHubRESTClient("tok", transport=httpx.MockTransport(_handler))
    try:
        files = gh.get_pr_files("o/r", 9, per_page=30)
    finally:
        gh.close()

    assert len(files) == 31
    assert any(f.filename == ".github/workflows/ci.yml" for f in files)

    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    facts = PRFacts(
        number=9,
        base_sha="b0",
        head_sha="h1",
        files=files,
        additions=31,
        trust_tier="trusted",
        guard_verdict="clean",
    )
    cls = RuleBasedClassifier().classify(facts, cfg)
    assert cls.type == "security_sensitive"
    dec = decide_merge(
        facts,
        cls,
        [Evidence(kind="ci", status="pass", head_sha="h1")],
        cfg,
        RepoState(session_active=True),
    )
    assert dec.allowed is False and dec.rule == "hard_floor.paths"


@pytest.mark.security
def test_get_pr_files_handles_exact_30_empty_page_and_errors() -> None:
    # Exact 30 with empty second page
    def _exact30(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        return httpx.Response(200, json=_file_entries("f", 30) if page == "1" else [])

    gh = GitHubRESTClient("tok", transport=httpx.MockTransport(_exact30))
    try:
        assert len(gh.get_pr_files("o/r", 1, per_page=30)) == 30
    finally:
        gh.close()

    # Rate limit on page 1 -> fail closed
    def _ratelimit(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "rate limit"})

    gh_rl = GitHubRESTClient("tok", transport=httpx.MockTransport(_ratelimit))
    try:
        with pytest.raises(ExternalServiceError, match="rate limit"):
            gh_rl.get_pr_files("o/r", 1)
    finally:
        gh_rl.close()

    # Malformed Link header -> fail closed
    def _bad_link(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[], headers={"Link": 'not-a-valid-link; rel="next"'})

    gh_bl = GitHubRESTClient("tok", transport=httpx.MockTransport(_bad_link))
    try:
        with pytest.raises(ExternalServiceError, match="Malformed GitHub Link"):
            gh_bl.get_pr_files("o/r", 1)
    finally:
        gh_bl.close()

    # Pagination loop -> fail closed
    def _loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_file_entries("x", 1),
            headers={"Link": '<https://api.github.com/repos/o/r/pulls/1/files?page=2>; rel="next"'},
        )

    gh_loop = GitHubRESTClient("tok", transport=httpx.MockTransport(_loop))
    try:
        with pytest.raises(ExternalServiceError, match="Pagination loop"):
            gh_loop.get_pr_files("o/r", 1, per_page=10, max_pages=5)
    finally:
        gh_loop.close()

    # Error on later page -> fail closed
    def _page2_err(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("page") == "1":
            return httpx.Response(200, json=_file_entries("p", 2))
        return httpx.Response(500, json={"message": "server error"})

    gh_p2 = GitHubRESTClient("tok", transport=httpx.MockTransport(_page2_err))
    try:
        with pytest.raises(ExternalServiceError, match="failed"):
            gh_p2.get_pr_files("o/r", 1, per_page=2)
    finally:
        gh_p2.close()


@pytest.mark.security
def test_veto_persists_and_blocks_merge_and_release_requires_rescreen(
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

    # Seed merge job + PR item
    ddb_store.put_item({"PK": "ITEM#42#PR#7", "SK": "MERGEJOB#j1", "status": "awaiting_veto"})
    pk, sk = item_key("42", "pr", 7)
    ddb_store.put_item({"PK": pk, "SK": sk, "state": PRLifecycleState.AWAITING_VETO.value})

    # /veto updates MERGEJOB, writes VETO#ACTIVE, and is idempotent
    for _ in range(2):
        res = handle_slash_command(
            repo_id="42",
            repo_full_name="org/repo",
            sender_login="maintainer",
            comment_body="/veto",
            item_number=7,
            item_type="pr",
            head_sha="h1",
            config=cfg,
            store=ddb_store,
            object_store=object_store,
            gh_read=fake_gh,
        )
        assert res.handled

    assert ddb_store.get_item("ITEM#42#PR#7", "MERGEJOB#j1")["status"] == "vetoed"
    assert ddb_store.get_item("ITEM#42#PR#7", "VETO#ACTIVE")["vetoed_by"] == "maintainer"

    # Even a brand-new awaiting_veto MergeJob is blocked by persistent VETO#ACTIVE
    new_job = MergeJob(
        job_id="j2",
        repo_id="42",
        pr_number=7,
        verified_sha="h1",
        veto_until=datetime.now(UTC),
    )
    facts = PRFacts(
        number=7,
        base_sha="b0",
        head_sha="h1",
        files=[FileChange(filename="README.md", additions=1)],
        additions=1,
        trust_tier="trusted",
        guard_verdict="clean",
    )
    merge_res = execute_merge(
        repo_full_name="org/repo",
        job=new_job,
        facts=facts,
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
    assert merge_res.merged is False and merge_res.decision.rule == "vetoed"

    # /release transitions QUARANTINED -> CLASSIFIED with requires_rescreen=True
    q_pk, q_sk = item_key("42", "issue", 15)
    ddb_store.put_item(
        {"PK": q_pk, "SK": q_sk, "state": PRLifecycleState.QUARANTINED.value, "verdict": "blocked"}
    )
    rel = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/release",
        item_number=15,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=ddb_store,
        object_store=object_store,
        gh_read=fake_gh,
    )
    assert rel.handled
    updated = ddb_store.get_item(q_pk, q_sk)
    assert updated["state"] == PRLifecycleState.CLASSIFIED.value
    assert updated["verdict"] == "suspicious"
    assert updated["requires_rescreen"] is True
    assert updated["released_by"] == "maintainer"


@pytest.mark.security
def test_comment_filter_grounded_citation_enforcement() -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx_ok = ItemContext(
        repo_id="1",
        item_type="issue",
        number=1,
        verdict="clean",
        has_cited_source=True,
        retrieved_paths=["README.md", "docs/setup.md"],
        fallback_reply="A maintainer will look at this after 2027-01-02.",
    )

    # Valid citation passes
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "Check README.md", "cited_paths": ["README.md"]},
                source="draft_reply",
            ),
            ctx_ok,
        ).allowed
        is True
    )

    # Missing citation denied
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "Install with pip"},
                source="draft_reply",
            ),
            ctx_ok,
        ).rule
        == "comment_filter.missing_citation"
    )

    # Fabricated citation denied
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "See SECRET.md", "cited_paths": ["SECRET.md"]},
                source="draft_reply",
            ),
            ctx_ok,
        ).rule
        == "comment_filter.fabricated_citation"
    )

    # Malformed citation denied
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "See docs", "cited_paths": [""]},
                source="draft_reply",
            ),
            ctx_ok,
        ).rule
        == "comment_filter.malformed_citation"
    )

    # Empty context evidence denied
    ctx_empty = ItemContext(
        repo_id="1", item_type="issue", number=1, verdict="clean", has_cited_source=False
    )
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "See README.md", "cited_paths": ["README.md"]},
                source="draft_reply",
            ),
            ctx_empty,
        ).rule
        == "comment_filter.missing_evidence"
    )

    # Fallback reply allowed ONLY with explicit application-set is_fallback_reply=True
    ctx_fallback = ctx_empty.model_copy(update={"is_fallback_reply": True})
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="issue#1",
                payload={"body": "A maintainer will look at this after 2027-01-02."},
                source="draft_reply",
            ),
            ctx_fallback,
        ).allowed
        is True
    )

    # Non-draft_reply conversational comment unaffected
    assert (
        filt.check(
            ActionProposal(
                kind="comment",
                target="pr#2",
                payload={"body": "Summary of changes."},
                source="summarise_pr",
            ),
            ctx_empty,
        ).allowed
        is True
    )


@pytest.mark.unit
def test_sam_template_complete_and_agent_has_no_github_secrets() -> None:
    assert validate_template(Path("infra/template.yaml")) == []
    data = yaml.load(Path("infra/template.yaml").read_text(encoding="utf-8"), Loader=_CFNSafeLoader)  # noqa: S506
    resources = data["Resources"]
    expected_lambdas = {
        "WebhookIntakeFn",
        "EventProcessorFn",
        "AgentRunnerFn",
        "ActionExecutorFn",
        "SessionControlFn",
        "MergeExecutorFn",
        "TimerHandlerFn",
        "DigestFn",
        "IncidentManagerFn",
    }
    assert expected_lambdas <= set(resources.keys())
    assert "DigestTopic" in resources
    assert "AlertEmailSubscription" in resources

    # AgentRunnerFn must NEVER have Secrets Manager access
    agent_policies = str(resources["AgentRunnerFn"]["Properties"]["Policies"])
    assert "secretsmanager" not in agent_policies.lower()
