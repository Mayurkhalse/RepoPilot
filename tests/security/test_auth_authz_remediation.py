"""Security regression tests for AA-001, AA-002, AA-003, and AA-004."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any

import pytest

from agent.nodes.workflow_nodes import AgentDependencies, detect_duplicate
from agent.state import AgentState
from core.bedrock import pack_float32_vector, text_sha256
from core.ddb import (
    active_session_key,
    delivery_key,
    embedding_key,
    repo_meta_key,
    verify_repo_installation_binding,
)
from core.errors import AuthorizationError
from core.models import ItemRef, RepoRef
from functions.action_executor import handler as action_exec_mod
from functions.agent_runner import handler as agent_runner_mod
from functions.event_processor.handler import get_active_incident_level
from functions.incident_manager.handler import set_incident_level
from functions.merge_executor import handler as merge_exec_mod
from functions.session_control import handler as session_ctrl_mod
from functions.webhook_intake.handler import InMemorySQSFifoQueue, handle_webhook


@pytest.mark.security
def test_aa001_installation_binding_validation_and_lambda_gates(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any
) -> None:
    pk, sk = repo_meta_key("42")
    ddb_store.put_item({"PK": pk, "SK": sk, "installation_id": 777})

    # Valid binding passes
    verify_repo_installation_binding(ddb_store, "42", 777)

    # Mismatch, missing repo, missing installation_id, invalid id all fail closed
    with pytest.raises(AuthorizationError, match="mismatch"):
        verify_repo_installation_binding(ddb_store, "42", 999)
    with pytest.raises(AuthorizationError, match="not found"):
        verify_repo_installation_binding(ddb_store, "999", 777)
    with pytest.raises(AuthorizationError, match="Invalid"):
        verify_repo_installation_binding(ddb_store, "42", 0)

    ddb_store.put_item({"PK": "REPO#43", "SK": "META", "full_name": "o/r"})
    with pytest.raises(AuthorizationError, match="missing installation_id"):
        verify_repo_installation_binding(ddb_store, "43", 777)

    # DynamoDB lookup failure fails closed
    class _BrokenStore:
        def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> Any:
            raise RuntimeError("ddb down")

    with pytest.raises(RuntimeError, match="ddb down"):
        verify_repo_installation_binding(_BrokenStore(), "42", 777)  # type: ignore[arg-type]

    # All 3 internal Lambdas reject mismatched installation_id BEFORE minting token
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")
    monkeypatch.setattr("core.ddb.BotoDynamoDBStore", lambda *a, **kw: ddb_store)
    mint_called = False

    def _fail_if_minted(*args: Any, **kwargs: Any) -> str:
        nonlocal mint_called
        mint_called = True
        raise AssertionError("mint_installation_token must NOT be called on binding mismatch")

    monkeypatch.setattr("core.github_client.mint_installation_token", _fail_if_minted)

    sc_res = session_ctrl_mod.lambda_handler(
        {
            "repo_id": "42",
            "repo_full_name": "org/repo",
            "sender_login": "maintainer",
            "comment_body": "/holiday status",
            "installation_id": 999,
        },
        None,
    )
    assert sc_res["ok"] is False and sc_res["error"] == "installation_binding_invalid"

    ae_res = action_exec_mod.lambda_handler(
        {
            "proposal": {"kind": "label", "target": "issue#1", "payload": {}, "source": "t"},
            "ctx": {"repo_id": "42", "item_type": "issue", "number": 1, "verdict": "clean"},
            "repo_full_name": "org/repo",
            "session_id": "s1",
            "installation_id": 999,
        },
        None,
    )
    assert ae_res["ok"] is False and ae_res["error"] == "installation_binding_invalid"

    me_res = merge_exec_mod.lambda_handler(
        {
            "repo_full_name": "org/repo",
            "installation_id": 999,
            "job": {
                "job_id": "j1",
                "repo_id": "42",
                "pr_number": 1,
                "verified_sha": "h1",
                "veto_until": datetime.now(UTC).isoformat(),
            },
            "facts": {
                "number": 1,
                "base_sha": "b0",
                "head_sha": "h1",
                "trust_tier": "trusted",
                "guard_verdict": "clean",
            },
            "classification": {"type": "docs", "size_tier": "xs", "risk_level": "low"},
            "evidence": [],
            "config": {"version": 1, "holiday_mode": {"back_on": "2027-01-02"}},
            "state": {"session_active": True},
        },
        None,
    )
    assert me_res["ok"] is False and me_res["error"] == "installation_binding_invalid"
    assert mint_called is False


@pytest.mark.security
def test_aa002_global_incident_propagates_and_malformed_fails_closed(
    monkeypatch: pytest.MonkeyPatch, ddb_store: Any
) -> None:
    assert get_active_incident_level(ddb_store, "42") == 0

    # Global incident level 2 blocks repo 42 and repo 99
    set_incident_level(ddb_store, repo_id="global", level=2, trigger="account_dlq")
    assert get_active_incident_level(ddb_store, "42") == 2
    assert get_active_incident_level(ddb_store, "99") == 2

    # Higher repo-specific incident wins
    set_incident_level(ddb_store, repo_id="42", level=3, trigger="repo_halt")
    assert get_active_incident_level(ddb_store, "42") == 3
    assert get_active_incident_level(ddb_store, "99") == 2

    # AgentRunnerFn enforces global incident even when caller passes level=0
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

    # Global recovery restores repo 99 while repo 42 remains halted
    set_incident_level(ddb_store, repo_id="global", level=0, trigger="recovered")
    assert get_active_incident_level(ddb_store, "99") == 0
    assert get_active_incident_level(ddb_store, "42") == 3

    # Malformed incident record fails closed to safe mode (2)
    ddb_store.put_item({"PK": "REPO#global", "SK": "INCIDENT#ACTIVE", "level": "corrupt"})
    assert get_active_incident_level(ddb_store, "99") == 2


@pytest.mark.security
def test_aa003_duplicate_detection_validates_model_id_and_text_hash(ddb_store: Any) -> None:
    class _CountingBedrock:
        model_id = "m-gen"
        embedding_model_id = "embed-v2"

        def __init__(self) -> None:
            self.embed_calls = 0

        def embed(self, text: str) -> list[float]:
            self.embed_calls += 1
            return [1.0, 0.0]

        def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {"is_duplicate": True, "candidate_number": 2, "reason": "same"}

        def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
            return {"action": "NONE"}

    # Seed: #1 mismatched model_id, #2 valid matching model_id, #3 missing metadata, #4 corrupt vec
    pk1, sk1 = embedding_key("42", 1)
    ddb_store.put_item(
        {
            "PK": pk1,
            "SK": sk1,
            "issue_number": 1,
            "title": "Old model issue",
            "vector": pack_float32_vector([1.0, 0.0]),
            "text_hash": text_sha256("old"),
            "model_id": "embed-v1",
        }
    )
    pk2, sk2 = embedding_key("42", 2)
    ddb_store.put_item(
        {
            "PK": pk2,
            "SK": sk2,
            "issue_number": 2,
            "title": "Valid same model issue",
            "vector": pack_float32_vector([1.0, 0.0]),
            "text_hash": text_sha256("valid"),
            "model_id": "embed-v2",
        }
    )
    pk3, sk3 = embedding_key("42", 3)
    ddb_store.put_item(
        {
            "PK": pk3,
            "SK": sk3,
            "issue_number": 3,
            "title": "Missing metadata",
            "vector": pack_float32_vector([1.0, 0.0]),
        }
    )
    pk4, sk4 = embedding_key("42", 4)
    ddb_store.put_item(
        {
            "PK": pk4,
            "SK": sk4,
            "issue_number": 4,
            "title": "Corrupt vec",
            "vector": b"\x01\x02",
            "text_hash": text_sha256("bad"),
            "model_id": "embed-v2",
        }
    )

    br = _CountingBedrock()
    state: AgentState = {
        "repo": RepoRef(repo_id="42", full_name="o/r", installation_id=1),
        "item": ItemRef(repo_id="42", item_type="issue", number=10),
        "screened_text": {"title": "Install bug", "body": "Crashes"},
        "duplicate_threshold": 0.88,
    }
    out = detect_duplicate(state, AgentDependencies(bedrock=br, store=ddb_store))
    assert br.embed_calls == 1
    assert [c.number for c in out["duplicate_candidates"]] == [2]

    # Re-running with identical canonical text and model_id reuses cached embedding
    out2 = detect_duplicate(dict(state), AgentDependencies(bedrock=br, store=ddb_store))  # type: ignore[arg-type]
    assert br.embed_calls == 1
    assert [c.number for c in out2["duplicate_candidates"]] == [2]

    # Changed text invalidates cache and recomputes embedding
    changed_state: AgentState = {
        **state,
        "screened_text": {"title": "Different bug", "body": "New details"},
    }
    detect_duplicate(changed_state, AgentDependencies(bedrock=br, store=ddb_store))
    assert br.embed_calls == 2


@pytest.mark.security
def test_aa004_webhook_delivery_dedupe_and_expired_ttl(ddb_store: Any) -> None:
    secret = "wh-secret"  # noqa: S105
    queue = InMemorySQSFifoQueue()
    s_pk, s_sk = active_session_key("42")
    ddb_store.put_item({"PK": s_pk, "SK": s_sk, "session_id": "s1"})

    payload = {"action": "opened", "repository": {"id": 42}, "issue": {"number": 1}}
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()

    def _post(delivery_id: str) -> dict[str, Any]:
        return handle_webhook(
            {
                "headers": {
                    "X-GitHub-Event": "issues",
                    "X-GitHub-Delivery": delivery_id,
                    "X-Hub-Signature-256": sig,
                },
                "body": raw.decode(),
            },
            webhook_secret=secret,
            store=ddb_store,
            queue=queue,
        )

    assert _post("d-1")["statusCode"] == 202
    assert _post("d-1")["statusCode"] == 200  # duplicate rejected
    assert _post("d-2")["statusCode"] == 202  # distinct delivery ID accepted

    # Simulate expired TTL record -> legitimate redelivery accepted
    dpk, dsk = delivery_key("d-1")
    ddb_store.put_item({"PK": dpk, "SK": dsk, "ttl": int(time.time()) - 10})
    assert _post("d-1")["statusCode"] == 202
