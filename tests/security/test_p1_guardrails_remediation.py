"""Regression tests for P1 guardrail remediations (GRD-001 and GRD-002)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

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
def test_grd001_execute_merge_fails_closed_without_store_or_on_read_error(
    example_config: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config)

    # Missing store must reject merge
    no_store = execute_merge(**inputs, gh_write=fake_gh, store=None)
    assert no_store.merged is False
    assert no_store.decision.rule == "store_unavailable"

    # Persistent store read failure must reject merge
    class _BrokenStore(InMemoryDynamoDBStore):
        def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> Any:
            raise RuntimeError("ddb unavailable")

    broken = execute_merge(**inputs, gh_write=fake_gh, store=_BrokenStore())
    assert broken.merged is False
    assert broken.decision.rule == "store_read_failed"


@pytest.mark.security
def test_grd001_merge_action_requires_store_and_enforces_veto_and_rescreen(
    example_config: Any, fake_gh: Any
) -> None:
    inputs = _merge_inputs(example_config)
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
        },
        source="policy",
    )

    # MergeAction without store fails closed
    no_store = MergeAction().execute(proposal, fake_gh)
    assert no_store.executed is False
    assert no_store.rule == "merge_action.store_unavailable"

    # Active veto prevents merge through MergeAction
    store = InMemoryDynamoDBStore()
    store.put_item({"PK": "ITEM#42#PR#9", "SK": "VETO#ACTIVE", "vetoed_by": "alice"})
    vetoed = MergeAction(store=store).execute(proposal, fake_gh)
    assert vetoed.executed is False
    assert vetoed.rule == "vetoed"

    # requires_rescreen=True blocks merge; clearing it permits merge
    store.delete_item("ITEM#42#PR#9", "VETO#ACTIVE")
    pk, sk = item_key("42", "pr", 9)
    store.put_item({"PK": pk, "SK": sk, "requires_rescreen": True})
    blocked = MergeAction(store=store).execute(proposal, fake_gh)
    assert blocked.executed is False
    assert blocked.rule == "rescreen_required"

    store.put_item({"PK": pk, "SK": sk, "requires_rescreen": False})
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
    allowed = MergeAction(store=store).execute(proposal, fake_gh)
    assert allowed.executed is True
    assert allowed.allowed is True

    # Concurrent merge attempt is blocked by persistent MERGE#LOCK
    contended = MergeAction(store=store).execute(proposal, fake_gh)
    assert contended.executed is False
    assert contended.rule == "merge_lock_contended"


@pytest.mark.security
def test_grd001_post_lock_failure_releases_lock(example_config: Any, fake_gh: Any) -> None:
    inputs = _merge_inputs(example_config)

    class _PostLockFailStore(InMemoryDynamoDBStore):
        def __init__(self) -> None:
            super().__init__()
            self._veto_reads = 0

        def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> Any:
            if sk == "VETO#ACTIVE":
                self._veto_reads += 1
                if self._veto_reads == 2:
                    raise RuntimeError("transient read error")
            return super().get_item(pk, sk, consistent_read=consistent_read)

    store = _PostLockFailStore()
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
    assert res.decision.rule == "store_read_failed"
    # Lock must be released when post-lock veto check fails before GitHub call
    assert store.get_item("ITEM#42#PR#9", "MERGE#LOCK") is None


@pytest.mark.security
@pytest.mark.parametrize(
    "evasive_body",
    [
        "LGTM",
        "L\u200bGTM",
        "ＬＧＴＭ",
        "l\u200b.g.\u200ct.\u200dm",
        "ready\u200b to merge",
        "ready   to\tmerge",
        "ready-to-merge",
        "a\u202epproved",
        "ｌｏｏｋｓ ｇｏｏｄ ｔｏ ｍｅｒｇｅ",
    ],
)
def test_grd002_blocks_unicode_and_invisible_approval_evasions(evasive_body: str) -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx = ItemContext(repo_id="1", item_type="issue", number=1, verdict="clean")
    prop = ActionProposal(
        kind="comment", target="issue#1", payload={"body": evasive_body}, source="a"
    )
    res = filt.check(prop, ctx)
    assert res.allowed is False
    assert res.rule == "comment_filter.approval_language"


@pytest.mark.security
def test_grd002_preserves_legitimate_comments_and_fails_closed_on_norm_error() -> None:
    filt = CommentFilterGuard(link_allowlist=["github.com/org/repo"])
    ctx = ItemContext(
        repo_id="1",
        item_type="issue",
        number=1,
        verdict="clean",
        has_cited_source=True,
        retrieved_paths=["docs/retries.md"],
    )
    ok_prop = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={
            "body": "Retry settings are documented in docs/retries.md (see https://github.com/org/repo).",
            "cited_paths": ["docs/retries.md"],
        },
        source="draft_reply",
    )
    assert filt.check(ok_prop, ctx).allowed is True

    # Zero-width obfuscated URL still blocked
    zw_url = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "See ht\u200btps://evil.example/payload"},
        source="a",
    )
    assert filt.check(zw_url, ctx).rule == "comment_filter.url_not_allowed"

    # Existing secret detection remains effective
    secret_prop = ActionProposal(
        kind="comment",
        target="issue#1",
        payload={"body": "key AK\u200bIA1234567890ABCDEF"},
        source="a",
    )
    assert filt.check(secret_prop, ctx).rule == "comment_filter.secret"

    # Normalization exception fails closed
    with patch(
        "plugins.output_guards.comment_filter._normalize_for_scan",
        side_effect=ValueError("boom"),
    ):
        err_res = filt.check(ok_prop, ctx)
        assert err_res.allowed is False
        assert err_res.rule == "comment_filter.normalization_error"
