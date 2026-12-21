"""Regression tests for P1.1 verification findings (P1IV-001, P1IV-002, P1IV-003)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from core.ddb import InMemoryDynamoDBStore, ack_key, item_key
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
from functions.merge_executor.handler import execute_merge
from plugins.actions.merge import MergeAction
from plugins.output_guards.comment_filter import CommentFilterGuard


def _merge_inputs(example_config: Any) -> dict[str, Any]:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    return {
        "repo_full_name": "org/repo",
        "job": MergeJob(
            job_id="j1",
            repo_id="42",
            pr_number=9,
            verified_sha="sha-ok",
            veto_until=datetime.now(UTC),
        ),
        "facts": PRFacts(
            number=9,
            base_sha="base-0",
            head_sha="sha-ok",
            files=[FileChange(filename="README.md", additions=2)],
            additions=2,
            trust_tier="trusted",
            guard_verdict="clean",
        ),
        "cls": Classification(type="docs", size_tier="xs", risk_level="low"),
        "evidence": [
            Evidence(kind="ci", status="pass", head_sha="sha-ok"),
            Evidence(kind="maintainer_ack", status="pass", head_sha="sha-ok"),
        ],
        "cfg": cfg,
        "state": RepoState(session_active=True),
    }


@pytest.mark.security
def test_p1iv001_merge_action_ignores_payload_store_and_uses_trusted_store(
    example_config: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config)

    class _NoOpFakeStore(InMemoryDynamoDBStore):
        def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> Any:
            return None

    proposal = ActionProposal(
        kind="merge",
        target="pr#9",
        payload={
            "repo_full_name": inputs["repo_full_name"],
            "job": inputs["job"],
            "facts": inputs["facts"],
            "classification": inputs["cls"],
            "evidence": inputs["evidence"],
            "config": inputs["cfg"],
            "state": inputs["state"],
            "store": _NoOpFakeStore(),
        },
        source="policy",
    )

    # Without constructor-injected store, payload["store"] must NOT be accepted
    rejected = MergeAction().execute(proposal, fake_gh)
    assert rejected.executed is False
    assert rejected.rule == "merge_action.store_unavailable"

    # With trusted constructor-injected store, payload["store"] cannot bypass veto
    trusted_store = InMemoryDynamoDBStore()
    trusted_store.put_item({"PK": "ITEM#42#PR#9", "SK": "VETO#ACTIVE", "vetoed_by": "owner"})
    vetoed = MergeAction(store=trusted_store).execute(proposal, fake_gh)
    assert vetoed.executed is False
    assert vetoed.rule == "vetoed"

    # Payload["store"] cannot bypass requires_rescreen either
    trusted_store.delete_item("ITEM#42#PR#9", "VETO#ACTIVE")
    pk, sk = item_key("42", "pr", 9)
    trusted_store.put_item({"PK": pk, "SK": sk, "requires_rescreen": True})
    rescreen_blocked = MergeAction(store=trusted_store).execute(proposal, fake_gh)
    assert rescreen_blocked.executed is False
    assert rescreen_blocked.rule == "rescreen_required"


@pytest.mark.security
def test_p1iv002_lock_release_failure_preserves_original_error_and_flags_uncertain(
    example_config: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config)

    class _ReleaseFailStore(InMemoryDynamoDBStore):
        def __init__(self) -> None:
            super().__init__()
            self._veto_reads = 0

        def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> Any:
            if sk == "VETO#ACTIVE":
                self._veto_reads += 1
                if self._veto_reads == 2:
                    raise TimeoutError("ddb read timed out")
            return super().get_item(pk, sk, consistent_read=consistent_read)

        def delete_item(self, pk: str, sk: str, *, expected_job_id: str | None = None) -> None:
            raise OSError("ddb delete failed")

    store = _ReleaseFailStore()
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    store.put_item(
        {
            "PK": ak_pk,
            "SK": ak_sk,
            "user": "maintainer",
            "head_sha": "sha-ok",
            "at": "2026-01-01T00:00:00+00:00",
        }
    )
    res = execute_merge(**inputs, gh_write=fake_gh, store=store)
    assert res.merged is False
    assert res.uncertain_outcome is True
    assert res.decision.rule == "store_read_failed"
    assert "TimeoutError" in res.decision.reason
    assert "lock release failed (OSError)" in res.decision.reason
    assert "lock released" not in res.decision.reason


@pytest.mark.security
@pytest.mark.parametrize(
    "evasive_body",
    [
        "&#76;GTM",
        "&#x4C;GTM",
        "L**G**TM",
        "L__G__TM",
        "`LGTM`",
        "a**pproved** \u200bnow",
        "&#x72;eady _to_ `merge`",
    ],
)
def test_p1iv003_blocks_html_entity_and_markdown_approval_evasions(evasive_body: str) -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx = ItemContext(repo_id="1", item_type="issue", number=1, verdict="clean")
    prop = ActionProposal(
        kind="comment", target="issue#1", payload={"body": evasive_body}, source="a"
    )
    res = filt.check(prop, ctx)
    assert res.allowed is False
    assert res.rule == "comment_filter.approval_language"


@pytest.mark.security
def test_p1iv003_legitimate_code_comment_remains_publishable() -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx = ItemContext(
        repo_id="1",
        item_type="issue",
        number=1,
        verdict="clean",
        has_cited_source=True,
        retrieved_paths=["docs/retries.md"],
    )
    body = (
        "Configure `retry_max_attempts = 3` in **docs/retries.md** and run `pytest tests/` "
        "to verify the timeout settings."
    )
    prop = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": body, "cited_paths": ["docs/retries.md"]},
        source="draft_reply",
    )
    res = filt.check(prop, ctx)
    assert res.allowed is True
    assert prop.payload["body"] == body
