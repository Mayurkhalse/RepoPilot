"""Integration tests for EventProcessorFn Lambda-to-Lambda orchestration."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from agent.nodes.workflow_nodes import AgentDependencies
from core.config import Config, HolidayModeConfig
from core.ddb import InMemoryDynamoDBStore, active_session_key
from core.errors import AuthorizationError, ExternalServiceError
from core.models import ActionProposal, ActionResult, FileChange, ItemContext
from core.s3 import InMemoryObjectStore
from functions.event_processor.handler import lambda_handler
from functions.event_processor.orchestrator import (
    OrchestratorDependencies,
    process_event_envelope,
)
from plugins.guards.heuristics import HeuristicsGuard
from plugins.output_guards.action_validator import ActionValidatorGuard
from plugins.output_guards.comment_filter import CommentFilterGuard


def _base_deps(
    store: InMemoryDynamoDBStore,
    *,
    agent_invoker: Any = None,
    action_invoker: Any = None,
    session_invoker: Any = None,
    gh_read_factory: Any = None,
) -> OrchestratorDependencies:
    cfg = Config(holiday_mode=HolidayModeConfig(back_on="2027-01-10"))
    return OrchestratorDependencies(
        config=cfg,
        store=store,
        object_store=InMemoryObjectStore(),
        input_guards=[HeuristicsGuard()],
        output_guards=[
            CommentFilterGuard(
                link_allowlist=cfg.guardrails.output.link_allowlist,
                max_chars=cfg.guardrails.output.max_comment_chars,
            ),
            ActionValidatorGuard(),
        ],
        agent_deps=AgentDependencies(bedrock=None, store=store),
        agent_invoker=agent_invoker,
        action_invoker=action_invoker,
        session_invoker=session_invoker,
        gh_read_factory=gh_read_factory,
    )


def _issue_envelope(delivery_id: str) -> dict[str, Any]:
    return {
        "delivery_id": delivery_id,
        "event_name": "issues",
        "payload": {
            "action": "opened",
            "repository": {"id": 123, "full_name": "octo/repo", "default_branch": "main"},
            "installation": {"id": 77},
            "sender": {"login": "alice"},
            "issue": {
                "number": 5,
                "title": "How to configure retries?",
                "body": "Where are retry settings documented?",
                "author_association": "NONE",
                "user": {"login": "alice"},
            },
        },
    }


def _slash_envelope(delivery_id: str) -> dict[str, Any]:
    return {
        "delivery_id": delivery_id,
        "event_name": "issue_comment",
        "payload": {
            "action": "created",
            "repository": {"id": 123, "full_name": "octo/repo", "default_branch": "main"},
            "installation": {"id": 77},
            "sender": {"login": "maintainer"},
            "issue": {
                "number": 9,
                "title": "Control issue",
                "body": "",
                "author_association": "OWNER",
                "user": {"login": "maintainer"},
            },
            "comment": {
                "body": "/holiday status",
                "author_association": "OWNER",
            },
        },
    }


@pytest.mark.integration
def test_issue_triage_uses_agent_and_action_invokers_idempotently() -> None:
    store = InMemoryDynamoDBStore()
    pk, sk = active_session_key("123")
    store.put_item({"PK": pk, "SK": sk, "session_id": "sess-1"})

    agent_calls: list[str] = []
    action_calls: list[tuple[str, int]] = []

    def agent_invoker(
        state: Any, verdict: str, incident_level: int
    ) -> tuple[list[ActionProposal], list[str]]:
        agent_calls.append(f"{verdict}:{incident_level}:{state['item'].target}")
        proposal = ActionProposal(
            kind="comment",
            target="issue#5",
            payload={"body": "See docs/retries.md for retry settings."},
            source="agent",
        )
        return [proposal], ["docs/retries.md"]

    def action_invoker(
        proposal: ActionProposal,
        repo_full_name: str,
        session_id: str,
        ctx: ItemContext,
        incident_level: int,
        installation_id: int,
    ) -> ActionResult:
        action_calls.append((f"{repo_full_name}:{session_id}:{proposal.kind}", installation_id))
        return ActionResult(
            allowed=True,
            executed=True,
            kind=proposal.kind,
            target=proposal.target,
            rule="ok",
            reason="posted",
        )

    deps = _base_deps(store, agent_invoker=agent_invoker, action_invoker=action_invoker)
    env = _issue_envelope("deliv-100")

    res1 = process_event_envelope(env, deps)
    assert res1.handled is True
    assert res1.route == "issue_triage"
    assert len(agent_calls) == 1
    assert action_calls == [("octo/repo:sess-1:comment", 77)]
    assert res1.executed_actions[0].executed is True

    # Replaying the same delivery must NOT execute action_invoker a second time.
    res2 = process_event_envelope(env, deps)
    assert res2.handled is True
    assert len(action_calls) == 1
    assert res2.executed_actions[0].executed is False
    assert res2.executed_actions[0].rule == "duplicate_action_skipped"


@pytest.mark.integration
def test_slash_command_routes_through_session_invoker() -> None:
    store = InMemoryDynamoDBStore()
    captured: list[dict[str, Any]] = []

    def session_invoker(payload: dict[str, Any]) -> dict[str, Any]:
        captured.append(payload)
        return {"ok": True, "handled": True, "message": "Holiday mode is active."}

    deps = _base_deps(store, session_invoker=session_invoker)
    res = process_event_envelope(_slash_envelope("deliv-200"), deps)
    assert res.handled is True
    assert res.route == "session_control"
    assert len(captured) == 1
    assert captured[0]["installation_id"] == 77
    assert captured[0]["repo_id"] == "123"
    assert captured[0]["comment_body"] == "/holiday status"

    # Denied response from SessionControlFn maps to session_control_denied.
    denied_deps = _base_deps(
        store,
        session_invoker=lambda _p: {
            "ok": False,
            "error": "installation_binding_invalid",
            "message": "mismatch",
        },
    )
    res_denied = process_event_envelope(_slash_envelope("deliv-201"), denied_deps)
    assert res_denied.handled is False
    assert res_denied.route == "session_control_denied"


@pytest.mark.integration
def test_lambda_handler_reports_batch_item_failure_on_downstream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryDynamoDBStore()
    pk, sk = active_session_key("123")
    store.put_item({"PK": pk, "SK": sk, "session_id": "sess-1"})

    monkeypatch.setenv("REPOPILOT_DDB_TABLE_NAME", "tbl")
    monkeypatch.setenv("REPOPILOT_S3_BUCKET_NAME", "bkt")
    monkeypatch.setenv("REPOPILOT_AGENT_RUNNER_FN", "repopilot-agent-runner")
    monkeypatch.setenv("REPOPILOT_ACTION_EXECUTOR_FN", "repopilot-action-executor")
    monkeypatch.setenv("REPOPILOT_SESSION_CONTROL_FN", "repopilot-session-control")

    event = {
        "Records": [
            {
                "messageId": "msg-fail-1",
                "body": json.dumps(_issue_envelope("deliv-300")),
            }
        ]
    }

    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=store),
        patch("core.s3.BotoS3Store", return_value=InMemoryObjectStore()),
        patch(
            "core.lambda_invoke.invoke_json_lambda",
            side_effect=ExternalServiceError("AgentRunnerFn FunctionError"),
        ),
    ):
        resp = lambda_handler(event, None)

    assert resp == {"batchItemFailures": [{"itemIdentifier": "msg-fail-1"}]}


def _pr_envelope(delivery_id: str) -> dict[str, Any]:
    return {
        "delivery_id": delivery_id,
        "event_name": "pull_request",
        "payload": {
            "action": "opened",
            "repository": {"id": 123, "full_name": "octo/repo", "default_branch": "main"},
            "installation": {"id": 77},
            "sender": {"login": "bob"},
            "pull_request": {
                "number": 12,
                "title": "Update README",
                "body": "Fix typo",
                "author_association": "CONTRIBUTOR",
                "user": {"login": "bob"},
                "base": {"sha": "base123"},
                "head": {"sha": "head456", "ref": "docs/typo"},
            },
        },
    }


@pytest.mark.integration
def test_pull_request_uses_gh_read_factory_and_closes_client() -> None:
    store = InMemoryDynamoDBStore()
    pk, sk = active_session_key("123")
    store.put_item({"PK": pk, "SK": sk, "session_id": "sess-1"})

    closed: list[bool] = []
    factory_args: list[tuple[str, int]] = []
    agent_seen: list[str] = []

    class _FakeReadClient:
        def get_issue(self, full_name: str, number: int) -> dict[str, Any]:
            return {}

        def get_pr_files(self, full_name: str, number: int) -> list[FileChange]:
            return [FileChange(filename="README.md", additions=2, deletions=1)]

        def get_user_permission(self, full_name: str, username: str) -> str:
            return "read"

        def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
            return "success"

        def close(self) -> None:
            closed.append(True)

    def factory(repo_id: str, installation_id: int) -> _FakeReadClient:
        factory_args.append((repo_id, installation_id))
        return _FakeReadClient()

    def agent_invoker(
        state: Any, verdict: str, incident_level: int
    ) -> tuple[list[ActionProposal], list[str]]:
        agent_seen.append(state["classification"].type)
        return [], []

    deps = _base_deps(store, agent_invoker=agent_invoker, gh_read_factory=factory)
    res = process_event_envelope(_pr_envelope("deliv-400"), deps)

    assert res.handled is True
    assert res.route == "pull_request"
    assert factory_args == [("123", 77)]
    assert agent_seen == ["docs"]
    assert closed == [True]


@pytest.mark.integration
def test_pull_request_gh_read_factory_binding_error_fails_closed() -> None:
    store = InMemoryDynamoDBStore()
    pk, sk = active_session_key("123")
    store.put_item({"PK": pk, "SK": sk, "session_id": "sess-1"})

    agent_called = False

    def bad_factory(repo_id: str, installation_id: int) -> Any:
        raise AuthorizationError("installation binding mismatch")

    def agent_invoker(
        state: Any, verdict: str, incident_level: int
    ) -> tuple[list[ActionProposal], list[str]]:
        nonlocal agent_called
        agent_called = True
        return [], []

    deps = _base_deps(store, agent_invoker=agent_invoker, gh_read_factory=bad_factory)
    res = process_event_envelope(_pr_envelope("deliv-401"), deps)

    assert res.handled is False
    assert res.route == "pull_request_denied"
    assert "binding mismatch" in res.reason
    assert agent_called is False
