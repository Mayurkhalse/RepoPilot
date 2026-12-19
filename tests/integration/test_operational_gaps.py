"""Tests for post-AA operational gap fixes: installations, incidents, Lambda invoke, Binary."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from boto3.dynamodb.types import Binary

from agent.nodes.workflow_nodes import AgentDependencies, detect_duplicate
from agent.state import AgentState
from core.bedrock import pack_float32_vector, text_sha256, unpack_float32_vector
from core.ddb import (
    persist_installation_binding,
    repo_meta_key,
    revoke_installation_binding,
    verify_repo_installation_binding,
)
from core.errors import AuthorizationError, ExternalServiceError
from core.lambda_invoke import invoke_json_lambda
from core.models import ItemRef, RepoRef
from functions.agent_runner import handler as agent_runner_mod
from functions.event_processor.orchestrator import (
    OrchestratorDependencies,
    process_event_envelope,
)
from functions.incident_manager.handler import set_incident_level
from plugins.guards.heuristics import HeuristicsGuard


def _make_orch_deps(
    example_config: Any, ddb_store: Any, object_store: Any
) -> OrchestratorDependencies:
    return OrchestratorDependencies(
        config=example_config,
        store=ddb_store,
        object_store=object_store,
        input_guards=[HeuristicsGuard()],
        output_guards=[],
        agent_deps=AgentDependencies(store=ddb_store),
    )


@pytest.mark.integration
def test_installation_lifecycle_out_of_order_and_revocation(
    example_config: Any, ddb_store: Any, object_store: Any
) -> None:
    deps = _make_orch_deps(example_config, ddb_store, object_store)

    # Create installation binds repo 42 -> installation 100
    res = process_event_envelope(
        {
            "delivery_id": "d-inst-1",
            "event_name": "installation",
            "payload": {
                "action": "created",
                "event_ts": 200,
                "installation": {"id": 100},
                "repositories": [{"id": 42, "full_name": "org/repo", "default_branch": "main"}],
            },
        },
        deps,
    )
    assert res.handled and "bound=1" in res.reason
    verify_repo_installation_binding(ddb_store, "42", 100)

    # Stale out-of-order event (event_ts=100 < 200) must NOT overwrite binding
    assert (
        persist_installation_binding(
            ddb_store,
            repo_id="42",
            full_name="org/repo",
            installation_id=999,
            event_ts=100,
        )
        is False
    )
    verify_repo_installation_binding(ddb_store, "42", 100)

    # Unrelated installation cannot revoke repo 42 binding
    assert revoke_installation_binding(ddb_store, repo_id="42", installation_id=999) is False
    verify_repo_installation_binding(ddb_store, "42", 100)

    # installation_repositories added/removed
    add_res = process_event_envelope(
        {
            "delivery_id": "d-inst-2",
            "event_name": "installation_repositories",
            "payload": {
                "action": "added",
                "installation": {"id": 100},
                "repositories_added": [{"id": 43, "full_name": "org/repo2"}],
            },
        },
        deps,
    )
    assert add_res.handled and "bound=1" in add_res.reason
    verify_repo_installation_binding(ddb_store, "43", 100)

    rm_res = process_event_envelope(
        {
            "delivery_id": "d-inst-3",
            "event_name": "installation_repositories",
            "payload": {
                "action": "removed",
                "installation": {"id": 100},
                "repositories_removed": [{"id": 43, "full_name": "org/repo2"}],
            },
        },
        deps,
    )
    assert rm_res.handled and "revoked=1" in rm_res.reason
    pk, sk = repo_meta_key("43")
    assert ddb_store.get_item(pk, sk) is None

    # Installation deleted revokes remaining repo 42
    del_res = process_event_envelope(
        {
            "delivery_id": "d-inst-4",
            "event_name": "installation",
            "payload": {
                "action": "deleted",
                "installation": {"id": 100},
                "repositories": [{"id": 42, "full_name": "org/repo"}],
            },
        },
        deps,
    )
    assert del_res.handled and "revoked=1" in del_res.reason
    with pytest.raises(AuthorizationError):
        verify_repo_installation_binding(ddb_store, "42", 100)


@pytest.mark.security
def test_boolean_installation_ids_explicitly_rejected(ddb_store: Any) -> None:
    pk, sk = repo_meta_key("50")
    ddb_store.put_item({"PK": pk, "SK": sk, "installation_id": 1})

    with pytest.raises(AuthorizationError, match="Invalid installation_id type"):
        verify_repo_installation_binding(ddb_store, "50", True)  # type: ignore[arg-type]
    with pytest.raises(AuthorizationError, match="Invalid installation_id type"):
        verify_repo_installation_binding(ddb_store, "50", False)  # type: ignore[arg-type]

    # Stored boolean installation_id also rejected
    ddb_store.put_item({"PK": pk, "SK": sk, "installation_id": True})
    with pytest.raises(AuthorizationError, match="missing installation_id"):
        verify_repo_installation_binding(ddb_store, "50", 1)

    assert (
        persist_installation_binding(ddb_store, repo_id="51", full_name="o/r", installation_id=True)
        is False
    )
    assert revoke_installation_binding(ddb_store, repo_id="50", installation_id=True) is False


@pytest.mark.security
def test_agent_runner_checks_global_incident_even_when_repo_id_empty(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any
) -> None:
    set_incident_level(ddb_store, repo_id="global", level=3, trigger="budget_halt")
    monkeypatch.setattr("core.ddb.BotoDynamoDBStore", lambda *a, **kw: ddb_store)

    resp = agent_runner_mod.lambda_handler(
        {
            "verdict": "clean",
            "incident_level": 0,
            "state": {
                "repo": {"repo_id": "", "full_name": "o/r", "installation_id": 1},
                "item": {"repo_id": "", "item_type": "issue", "number": 1},
                "screened_text": {"title": "hi"},
            },
        },
        None,
    )
    assert resp["ok"] is False
    assert resp["error"] == "missing_repo_id"
    assert resp["incident_level"] == 3


@pytest.mark.unit
def test_invoke_json_lambda_handles_success_and_errors() -> None:
    class _FakeLambda:
        def __init__(self, body: bytes, func_err: str | None = None) -> None:
            self._body = body
            self._func_err = func_err

        def invoke(self, **kwargs: Any) -> dict[str, Any]:
            res: dict[str, Any] = {"Payload": io.BytesIO(self._body)}
            if self._func_err:
                res["FunctionError"] = self._func_err
            return res

    assert invoke_json_lambda("fn-a", {"x": 1}, client=_FakeLambda(b'{"ok": true}')) == {"ok": True}

    with pytest.raises(ExternalServiceError, match="must not be empty"):
        invoke_json_lambda("", {}, client=_FakeLambda(b"{}"))
    with pytest.raises(ExternalServiceError, match="FunctionError"):
        invoke_json_lambda("fn-a", {}, client=_FakeLambda(b"{}", func_err="Unhandled"))
    with pytest.raises(ExternalServiceError, match="non-object"):
        invoke_json_lambda("fn-a", {}, client=_FakeLambda(json.dumps([1, 2]).encode()))


@pytest.mark.unit
def test_boto3_binary_vector_deserialization_in_detect_duplicate(ddb_store: Any) -> None:
    vec = [1.0, 0.0, 0.0]
    ddb_binary = Binary(pack_float32_vector(vec))
    assert unpack_float32_vector(bytes(ddb_binary)) == pytest.approx(vec, rel=1e-5)

    ddb_store.put_item(
        {
            "PK": "REPO#42",
            "SK": "EMB#ISSUE#5",
            "issue_number": 5,
            "title": "Existing issue",
            "vector": ddb_binary,
            "text_hash": text_sha256("existing"),
            "model_id": "embed-v1",
        }
    )

    class _FakeBR:
        model_id = "m"
        embedding_model_id = "embed-v1"

        def embed(self, text: str) -> list[float]:
            return list(vec)

        def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {"is_duplicate": True, "candidate_number": 5, "reason": "dup"}

        def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
            return {"action": "NONE"}

    state: AgentState = {
        "repo": RepoRef(repo_id="42", full_name="o/r", installation_id=1),
        "item": ItemRef(repo_id="42", item_type="issue", number=6),
        "screened_text": {"title": "New issue", "body": "Same"},
        "duplicate_threshold": 0.9,
    }
    out = detect_duplicate(state, AgentDependencies(bedrock=_FakeBR(), store=ddb_store))
    assert [c.number for c in out["duplicate_candidates"]] == [5]
