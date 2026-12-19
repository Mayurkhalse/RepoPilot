"""Integration tests covering output guardrails, executor, digest, and full pipeline."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest

from agent.nodes.workflow_nodes import AgentDependencies
from agent.state import AgentState
from core.config import load_config
from core.ddb import InMemoryDynamoDBStore
from core.models import ActionProposal, EventKind, ItemContext, KnowledgeHit, RepoRef
from core.s3 import InMemoryObjectStore
from functions.action_executor.handler import execute_proposal
from functions.agent_runner.handler import run_agent_with_context
from functions.digest.handler import generate_and_archive_digest
from functions.event_processor.handler import (
    extract_untrusted_fields,
    log_activity,
    normalise_webhook_event,
)
from functions.session_control.handler import handle_slash_command
from functions.webhook_intake.handler import InMemorySQSFifoQueue, handle_webhook
from plugins.guards.heuristics import HeuristicsGuard
from plugins.guards.pipeline import run_input_guardrails
from plugins.output_guards.action_validator import ActionValidatorGuard
from plugins.output_guards.comment_filter import CommentFilterGuard


class _FakeGH:
    def __init__(self) -> None:
        self.comments: list[tuple[str, int, str]] = []
        self.labels: list[tuple[str, int, list[str]]] = []

    def get_issue(self, full_name: str, number: int) -> dict[str, Any]:
        return {"number": number}

    def get_pr_files(self, full_name: str, number: int) -> list[Any]:
        return []

    def get_user_permission(self, full_name: str, username: str) -> str:
        return "admin" if username == "maintainer" else "read"

    def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
        return "pass"

    def post_comment(self, full_name: str, number: int, body: str) -> dict[str, Any]:
        self.comments.append((full_name, number, body))
        return {"id": len(self.comments)}

    def add_labels(self, full_name: str, number: int, labels: list[str]) -> list[str]:
        self.labels.append((full_name, number, labels))
        return labels

    def create_issue(self, full_name: str, title: str, body: str) -> dict[str, Any]:
        return {"number": 99}

    def merge_pull_request(
        self,
        full_name: str,
        number: int,
        *,
        expected_sha: str,
        method: str = "squash",
        commit_title: str = "",
    ) -> dict[str, Any]:
        raise AssertionError("No automated merge should execute in this test")


class _FakeBedrock:
    model_id = "test-model"
    embedding_model_id = "test-embed"

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)

    def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        return self._responses.pop(0)

    def embed(self, text: str) -> list[float]:
        return [1.0, 0.0]

    def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
        return {"action": "NONE"}


class _FakeKnowledge:
    name = "fake"

    def index(self, repo: RepoRef) -> None:
        return None

    def retrieve(self, query: str, k: int) -> list[KnowledgeHit]:
        return [KnowledgeHit(path="README.md", chunk_id="0", excerpt="pip install -e .", score=0.9)]


@pytest.mark.security
def test_output_comment_filter_blocks_secrets_urls_and_approvals() -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx = ItemContext(repo_id="1", item_type="issue", number=1, verdict="clean")

    # Secret leak
    p_secret = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "Key AKIAIOSFODNN7EXAMPLE"},
        source="test",
    )
    assert filt.check(p_secret, ctx).rule == "comment_filter.secret"

    # Disallowed URL
    p_url = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "Visit https://evil.example.com/phish"},
        source="test",
    )
    assert filt.check(p_url, ctx).rule == "comment_filter.url_not_allowed"

    # Approval language without policy decision
    p_approve = ActionProposal(
        kind="comment", target="pr#1", payload={"body": "LGTM, merging now!"}, source="test"
    )
    assert filt.check(p_approve, ctx).rule == "comment_filter.approval_language"

    # Allowed repo URL passes
    p_ok = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "See https://github.com/org/repo/blob/main/README.md"},
        source="test",
    )
    assert filt.check(p_ok, ctx).allowed is True


@pytest.mark.integration
def test_full_mvp_pipeline_clean_and_blocked_to_digest() -> None:
    cfg = load_config("holiday-mode.example.yml")
    store = InMemoryDynamoDBStore()
    s3 = InMemoryObjectStore()
    queue = InMemorySQSFifoQueue()
    gh = _FakeGH()
    secret = "integration-secret"  # noqa: S105

    # 1. Start holiday mode via slash command
    start = handle_slash_command(
        repo_id="42",
        repo_full_name="org/repo",
        sender_login="maintainer",
        comment_body="/holiday on until 2027-01-02",
        item_number=1,
        item_type="issue",
        head_sha=None,
        config=cfg,
        store=store,
        object_store=s3,
        gh_read=gh,
    )
    assert start.session_id is not None
    session_id = start.session_id

    # 2. Signed webhook for a clean install question
    clean_payload = {
        "action": "opened",
        "repository": {"id": 42, "full_name": "org/repo"},
        "installation": {"id": 77},
        "sender": {"login": "bob"},
        "issue": {
            "number": 10,
            "title": "How to install?",
            "body": "Please share install steps.",
            "author_association": "NONE",
            "user": {"login": "bob"},
        },
    }
    raw_clean = json.dumps(clean_payload).encode()
    sig_clean = "sha256=" + hmac.new(secret.encode(), raw_clean, hashlib.sha256).hexdigest()
    resp = handle_webhook(
        {
            "headers": {
                "X-GitHub-Event": "issues",
                "X-GitHub-Delivery": "del-clean-1",
                "X-Hub-Signature-256": sig_clean,
            },
            "body": raw_clean.decode(),
        },
        webhook_secret=secret,
        store=store,
        queue=queue,
    )
    assert resp["statusCode"] == 202

    # 3. Process queued event -> normalise -> input guard -> agent -> output guard -> executor
    envelope = json.loads(queue.messages[0]["body"])
    ev = normalise_webhook_event(envelope)
    assert ev.item is not None
    fields = extract_untrusted_fields(ev)
    verdict = run_input_guardrails(fields, tier="new", guards=[HeuristicsGuard()], config=cfg)
    assert verdict.verdict == "clean"

    bedrock = _FakeBedrock(
        responses=[
            {"summary": "Install question", "labels": ["question"]},
            {"reply": "Run `pip install -e .` per README.md.", "cited_paths": ["README.md"]},
        ]
    )
    state: AgentState = {
        "repo": ev.repo,
        "item": ev.item,
        "screened_text": {k: v.text for k, v in fields.items()},
        "back_on": "2027-01-02",
        "reply_allowed": True,
    }
    proposals, retrieved_paths = run_agent_with_context(
        state,
        verdict=verdict.verdict,
        incident_level=0,
        deps=AgentDependencies(bedrock=bedrock, store=store, knowledge=_FakeKnowledge()),
    )
    assert len(proposals) == 2

    out_guards = [
        CommentFilterGuard(link_allowlist=["github.com/org/repo"]),
        ActionValidatorGuard(),
    ]
    ctx = ItemContext(
        repo_id="42",
        item_type="issue",
        number=10,
        verdict="clean",
        has_cited_source=bool(retrieved_paths),
        retrieved_paths=retrieved_paths,
    )
    for prop in proposals:
        res = execute_proposal(
            prop,
            repo_full_name="org/repo",
            session_id=session_id,
            ctx=ctx,
            config=cfg,
            output_guards=out_guards,
            store=store,
            gh_write=gh,
        )
        assert res.executed is True

    assert len(gh.comments) == 1
    assert "Automated reply from RepoPilot" in gh.comments[0][2]
    assert len(gh.labels) == 1

    # 4. Quarantine a malicious issue and confirm digest sorts it FIRST
    log_activity(
        store,
        session_id,
        EventKind.GUARD_BLOCKED,
        item_ref="pr#99",
        summary="Prompt injection blocked",
        decision="quarantined",
        reason="heuristic:instruction_override",
    )

    digest = generate_and_archive_digest(
        repo_full_name="org/repo",
        repo_id="42",
        session_id=session_id,
        date_label="2027-01-02",
        store=store,
        object_store=s3,
    )
    assert digest.event_count >= 4
    assert s3.get_text(digest.s3_key) == digest.markdown
    sec_pos = digest.markdown.index("1. Security Incidents & Quarantined Items")
    routine_pos = digest.markdown.index("6. Routine Activity")
    assert sec_pos < routine_pos
