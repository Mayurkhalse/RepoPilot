"""Regression tests for the four Milestone 1 production findings (A1–A4)."""

from __future__ import annotations

from typing import Any

import pytest

from agent.nodes.workflow_nodes import AgentDependencies
from core.config import Config, HolidayModeConfig
from core.ddb import InMemoryDynamoDBStore, ack_key, active_session_key, merge_job_key, verdict_key
from core.models import FileChange
from core.s3 import InMemoryObjectStore
from functions.event_processor.handler import normalise_webhook_event, persist_verdict
from functions.event_processor.orchestrator import OrchestratorDependencies, process_event_envelope
from functions.merge_executor.handler import _load_latest_guard_verdict
from plugins.guards.heuristics import HeuristicsGuard
from plugins.output_guards.action_validator import ActionValidatorGuard
from plugins.output_guards.comment_filter import CommentFilterGuard


def _make_deps(
    store: InMemoryDynamoDBStore,
    *,
    bot_login: str = "repopilotdev-rbac[bot]",
    gh_read: Any | None = None,
) -> OrchestratorDependencies:
    cfg = Config(holiday_mode=HolidayModeConfig(back_on="TBD"))
    return OrchestratorDependencies(
        config=cfg,
        store=store,
        object_store=InMemoryObjectStore(),
        input_guards=[HeuristicsGuard()],
        output_guards=[
            CommentFilterGuard(link_allowlist=[], max_chars=4000),
            ActionValidatorGuard(),
        ],
        agent_deps=AgentDependencies(bedrock=None, store=store),
        gh_read=gh_read,
        bot_login=bot_login,
    )


def _activate_session(store: InMemoryDynamoDBStore, repo_id: str = "42") -> None:
    pk, sk = active_session_key(repo_id)
    store.put_item({"PK": pk, "SK": sk, "session_id": "sess-1"})


class _FakeReadGH:
    def get_pr_files(self, repo_full_name: str, number: int) -> list[FileChange]:
        return [FileChange(filename="README.md", additions=2, deletions=0)]

    def get_combined_ci_status(self, repo_full_name: str, ref: str) -> str:
        return "pass"


def _pr_envelope(
    action: str,
    *,
    sender_login: str = "maintainer",
    author_login: str = "maintainer",
    author_assoc: str = "OWNER",
    body: str = "Small docs update",
    merged: bool = False,
) -> dict[str, Any]:
    return {
        "delivery_id": f"deliv-pr-{action}-{sender_login}",
        "event_name": "pull_request",
        "payload": {
            "action": action,
            "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
            "installation": {"id": 77},
            "sender": {"login": sender_login},
            "pull_request": {
                "number": 3,
                "title": "Docs update",
                "body": body,
                "merged": merged,
                "user": {"login": author_login},
                "author_association": author_assoc,
                "base": {"sha": "a" * 40},
                "head": {"sha": "b" * 40, "ref": "docs/update"},
            },
        },
    }


# ---------------------------------------------------------------------------
# A1 — Pull request action filtering
# ---------------------------------------------------------------------------
@pytest.mark.unit
@pytest.mark.parametrize("action", ["opened", "synchronize", "reopened", "ready_for_review"])
def test_a1_screenable_pr_actions_are_classified(action: str) -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res = process_event_envelope(_pr_envelope(action), _make_deps(store, gh_read=_FakeReadGH()))
    assert res.handled is True
    assert res.route == "pull_request"


@pytest.mark.unit
def test_a1_pr_closed_and_draft_update_state_without_screening() -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res_closed = process_event_envelope(_pr_envelope("closed", merged=False), _make_deps(store))
    assert res_closed.handled is True
    assert res_closed.route == "pull_request_closed"
    assert store.get_item("REPO#42", "ITEM#pr#3")["state"] == "CLOSED"  # type: ignore[index]

    res_merged = process_event_envelope(_pr_envelope("closed", merged=True), _make_deps(store))
    assert res_merged.handled is True
    assert res_merged.route == "pull_request_closed"
    assert store.get_item("REPO#42", "ITEM#pr#3")["state"] == "MERGED"  # type: ignore[index]

    res_draft = process_event_envelope(_pr_envelope("converted_to_draft"), _make_deps(store))
    assert res_draft.handled is True
    assert res_draft.route == "pull_request_draft"
    assert store.get_item("REPO#42", "ITEM#pr#3")["state"] == "RECEIVED"  # type: ignore[index]


@pytest.mark.unit
def test_a1_pr_edited_screens_without_resummarizing() -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res = process_event_envelope(
        _pr_envelope("edited", sender_login="coderabbitai[bot]", author_login="maintainer"),
        _make_deps(store),
    )
    assert res.handled is True
    assert res.route == "pull_request_edited"
    assert res.proposals_count == 0


@pytest.mark.unit
@pytest.mark.parametrize("action", ["labeled", "assigned", "unknown_future_action"])
def test_a1_unknown_pr_actions_are_safely_ignored(action: str) -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res = process_event_envelope(_pr_envelope(action), _make_deps(store))
    assert res.handled is False
    assert res.route == "pull_request_ignored"


# ---------------------------------------------------------------------------
# A2 — Self-bot comment filtering
# ---------------------------------------------------------------------------
def _comment_envelope(sender_login: str, *, assoc: str = "NONE") -> dict[str, Any]:
    return {
        "delivery_id": f"deliv-comment-{sender_login}",
        "event_name": "issue_comment",
        "payload": {
            "action": "created",
            "repository": {"id": 42, "full_name": "org/repo", "default_branch": "main"},
            "installation": {"id": 77},
            "sender": {"login": sender_login},
            "issue": {"number": 3, "title": "Docs", "body": "", "user": {"login": "maintainer"}},
            "comment": {"body": "Automated summary", "author_association": assoc},
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize("self_login", ["repopilotdev-rbac[bot]", "REPOPILOTDEV-RBAC[BOT]"])
def test_a2_self_bot_comments_are_ignored(self_login: str) -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res = process_event_envelope(_comment_envelope(self_login), _make_deps(store))
    assert res.handled is False
    assert res.route == "self_bot_ignored"


@pytest.mark.unit
@pytest.mark.parametrize(
    "other_login",
    ["repopilotdev-rbac", "coderabbitai[bot]", "maintainer", "random-user", ""],
)
def test_a2_external_bots_humans_and_missing_sender_are_still_screened(other_login: str) -> None:
    store = InMemoryDynamoDBStore()
    _activate_session(store)
    res = process_event_envelope(_comment_envelope(other_login), _make_deps(store))
    assert res.route != "self_bot_ignored"


# ---------------------------------------------------------------------------
# A3 — Canonical ITEM# partition key casing + legacy fallback
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_a3_canonical_item_pr_key_casing_and_legacy_fallback() -> None:
    v_pk, _ = verdict_key("42", "pr", 3, "01V1")
    v_pk_upper, _ = verdict_key("42", "PR", 3, "01V1")
    a_pk, _ = ack_key("42", 3, "maintainer")
    m_pk, _ = merge_job_key("42", 3, "j1")
    assert v_pk == v_pk_upper == a_pk == m_pk == "ITEM#42#PR#3"

    # Canonical write is found directly by merge_executor loader
    store = InMemoryDynamoDBStore()
    from plugins.guards.pipeline import CombinedGuardVerdict

    verdict = CombinedGuardVerdict(
        verdict="clean",
        score=0.0,
        trust_tier="trusted",
        reasons=[],
        layers=[],
        fields_screened=["title"],
    )
    persist_verdict(store, "42", "pr", 3, verdict, head_sha="b" * 40)
    loaded, err_code, _ = _load_latest_guard_verdict(store, "42", 3, "b" * 40)
    assert loaded == "clean" and err_code is None

    # Legacy lowercase ITEM#42#pr#3 record remains readable without migration
    legacy_store = InMemoryDynamoDBStore()
    legacy_store.put_item(
        {
            "PK": "ITEM#42#pr#3",
            "SK": "VERDICT#01LEGACY",
            "verdict": "clean",
            "head_sha": "c" * 40,
        }
    )
    loaded_legacy, err_legacy, _ = _load_latest_guard_verdict(legacy_store, "42", 3, "c" * 40)
    assert loaded_legacy == "clean" and err_legacy is None


# ---------------------------------------------------------------------------
# A4 — PR body editor trust attribution
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_a4_editor_does_not_inherit_pr_author_trust() -> None:
    # Trusted PR author, external bot editor -> editor must NOT inherit OWNER trust
    ev_bot = normalise_webhook_event(
        _pr_envelope(
            "edited", sender_login="coderabbitai[bot]", author_login="owner", author_assoc="OWNER"
        )
    )
    assert ev_bot.sender_association == "NONE"
    assert ev_bot.item is not None and ev_bot.item.author_login == "owner"

    # Trusted PR author, untrusted human editor -> fail closed to NONE
    ev_human = normalise_webhook_event(
        _pr_envelope("edited", sender_login="stranger", author_login="owner", author_assoc="OWNER")
    )
    assert ev_human.sender_association == "NONE"

    # Missing sender -> fail closed to NONE
    ev_no_sender = normalise_webhook_event(
        _pr_envelope("edited", sender_login="", author_login="owner", author_assoc="OWNER")
    )
    assert ev_no_sender.sender_association == "NONE"

    # Missing author -> fail closed to NONE
    ev_no_author = normalise_webhook_event(
        _pr_envelope("edited", sender_login="owner", author_login="", author_assoc="OWNER")
    )
    assert ev_no_author.sender_association == "NONE"

    # Same actor as PR author -> retains verified author_association
    ev_same = normalise_webhook_event(
        _pr_envelope("edited", sender_login="Owner", author_login="owner", author_assoc="OWNER")
    )
    assert ev_same.sender_association == "OWNER"

    # Comment with missing author_association must NOT inherit issue/PR author association
    ev_comment = normalise_webhook_event(
        {
            "delivery_id": "d-c",
            "event_name": "issue_comment",
            "payload": {
                "action": "created",
                "repository": {"id": 42, "full_name": "org/repo"},
                "installation": {"id": 77},
                "sender": {"login": "owner"},
                "issue": {
                    "number": 1,
                    "user": {"login": "owner"},
                    "author_association": "OWNER",
                },
                "comment": {"body": "hi"},
            },
        }
    )
    assert ev_comment.sender_association == "NONE"

    # Mismatched comment author vs webhook sender -> fail closed to NONE
    ev_comment_mismatch = normalise_webhook_event(
        {
            "delivery_id": "d-cm",
            "event_name": "issue_comment",
            "payload": {
                "action": "created",
                "repository": {"id": 42, "full_name": "org/repo"},
                "installation": {"id": 77},
                "sender": {"login": "mallory"},
                "issue": {
                    "number": 1,
                    "user": {"login": "owner"},
                    "author_association": "OWNER",
                },
                "comment": {
                    "body": "spoofed",
                    "user": {"login": "owner"},
                    "author_association": "OWNER",
                },
            },
        }
    )
    assert ev_comment_mismatch.sender_association == "NONE"
