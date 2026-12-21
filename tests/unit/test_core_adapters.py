"""Unit tests for core AWS/GitHub adapters, timer, incident manager, and guard plugins."""

from __future__ import annotations

import io
import json
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from core.bedrock import BotoBedrockClient
from core.ddb import BotoDynamoDBStore
from core.errors import ExternalServiceError
from core.github_client import (
    GitHubRESTClient,
    create_github_app_jwt,
    mint_installation_token,
)
from core.models import FileChange, NormalisedText, PRFacts, RepoRef
from core.s3 import BotoS3Store
from core.secrets import get_secret_string
from functions.incident_manager.handler import set_incident_level
from functions.timer_handler.handler import route_timer_event
from plugins.guards.bedrock_guardrails import BedrockGuardrailsGuard
from plugins.guards.ml_classifier import MLClassifierGuard
from plugins.verifiers.ci_status import CIStatusVerifier


def _generate_rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return pem.decode("utf-8")


@pytest.mark.unit
def test_timer_handler_routes_valid_and_rejects_invalid() -> None:
    assert route_timer_event({"kind": "veto_expiry", "repo_id": "42", "job_id": "j1"})["ok"] is True
    assert route_timer_event({"kind": "session_end", "repo_id": "42"})["ok"] is True
    assert route_timer_event({"kind": "watch_expiry", "repo_id": "42"})["ok"] is True

    bad_kind = route_timer_event({"kind": "unknown", "repo_id": "42"})
    assert bad_kind["ok"] is False and "unknown_timer_kind" in bad_kind["reason"]

    no_repo = route_timer_event({"kind": "veto_expiry"})
    assert no_repo["ok"] is False and no_repo["reason"] == "missing_repo_id"


@pytest.mark.unit
def test_incident_manager_persists_and_rejects_invalid_level(ddb_store: Any) -> None:
    rec = set_incident_level(ddb_store, repo_id="42", level=2, trigger="dlq_depth", backlog_size=7)
    assert rec.level == 2 and rec.backlog_size == 7
    active = ddb_store.get_item("REPO#42", "INCIDENT#ACTIVE", consistent_read=True)
    assert active is not None and active["level"] == 2

    with pytest.raises(ValueError, match="between 0 and 3"):
        set_incident_level(ddb_store, repo_id="42", level=5, trigger="invalid")


@pytest.mark.unit
def test_bedrock_guardrails_plugin_behavior() -> None:
    item = NormalisedText(field="body", text="hello", original_len=5)

    # Unconfigured optional -> clean/skipped
    opt = BedrockGuardrailsGuard(client=None, required=False).screen(item, "known")
    assert opt.verdict_hint == "clean" and "skipped" in opt.reasons[0]

    # Unconfigured required -> fail closed suspicious
    req = BedrockGuardrailsGuard(client=None, required=True).screen(item, "known")
    assert req.verdict_hint == "suspicious" and "fail_closed" in req.reasons[0]

    # Intervened -> blocked
    class _InterveningClient:
        model_id = "m"
        embedding_model_id = "e"

        def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
            return {}

        def embed(self, text: str) -> list[float]:
            return [0.0]

        def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
            return {"action": "GUARDRAIL_INTERVENED"}

    blocked = BedrockGuardrailsGuard(client=_InterveningClient()).screen(item, "known")
    assert blocked.verdict_hint == "blocked" and blocked.score >= 0.9


@pytest.mark.unit
def test_ml_classifier_chunks_and_scores() -> None:
    scores = [0.2, 0.9]

    def _pred(chunk: str) -> float:
        return scores.pop(0)

    guard = MLClassifierGuard(predictor=_pred, chunk_chars=5)
    res = guard.screen(NormalisedText(field="body", text="1234567890", original_len=10), "known")
    assert res.score == 0.9
    assert res.verdict_hint == "blocked"


@pytest.mark.unit
def test_ci_status_verifier_pass_and_exception_fails_closed() -> None:
    facts = PRFacts(
        number=1,
        base_sha="b",
        head_sha="h1",
        files=[FileChange(filename="README.md")],
        trust_tier="trusted",
        guard_verdict="clean",
    )

    class _Ctx:
        def __init__(self, gh: Any) -> None:
            self.repo = RepoRef(repo_id="1", full_name="o/r", installation_id=1)
            self.github_client = gh

    class _PassGH:
        def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
            return "pass"

    class _ErrGH:
        def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
            raise RuntimeError("timeout")

    ev_pass = CIStatusVerifier().verify(facts, _Ctx(_PassGH()))
    assert ev_pass.status == "pass" and ev_pass.head_sha == "h1"

    ev_err = CIStatusVerifier().verify(facts, _Ctx(_ErrGH()))
    assert ev_err.status == "error" and "timeout" in ev_err.detail["error"]


@pytest.mark.unit
def test_secrets_manager_helper() -> None:
    class _FakeSM:
        def get_secret_value(self, SecretId: str) -> dict[str, Any]:
            if SecretId == "ok":
                return {"SecretString": "super-secret-value"}
            if SecretId == "empty":
                return {}
            raise RuntimeError("AccessDenied")

    assert get_secret_string("ok", client=_FakeSM()) == "super-secret-value"
    with pytest.raises(ExternalServiceError, match="must not be empty"):
        get_secret_string("", client=_FakeSM())
    with pytest.raises(ExternalServiceError, match="missing SecretString"):
        get_secret_string("empty", client=_FakeSM())
    with pytest.raises(ExternalServiceError, match="Secrets Manager lookup failed"):
        get_secret_string("denied", client=_FakeSM())


@pytest.mark.unit
def test_boto_ddb_s3_and_bedrock_adapters_with_fake_clients() -> None:
    # DynamoDB fake resource
    class _FakeTable:
        def __init__(self) -> None:
            self.store: dict[tuple[str, str], dict[str, Any]] = {}

        def get_item(self, Key: dict[str, str], ConsistentRead: bool = False) -> dict[str, Any]:
            item = self.store.get((Key["PK"], Key["SK"]))
            return {"Item": item} if item else {}

        def put_item(self, Item: dict[str, Any], **kwargs: Any) -> None:
            key = (Item["PK"], Item["SK"])
            if "ConditionExpression" in kwargs and key in self.store:
                err: Any = Exception("ConditionalCheckFailedException")
                err.response = {"Error": {"Code": "ConditionalCheckFailedException"}}
                raise err
            self.store[key] = Item

        def delete_item(self, Key: dict[str, str]) -> None:
            self.store.pop((Key["PK"], Key["SK"]), None)

        def update_item(self, **kwargs: Any) -> dict[str, Any]:
            return {"Attributes": {"count": 1}}

    class _FakeDDBResource:
        def __init__(self) -> None:
            self._table = _FakeTable()

        def Table(self, name: str) -> _FakeTable:
            return self._table

    ddb = BotoDynamoDBStore("test-table", resource=_FakeDDBResource())
    assert ddb.put_item({"PK": "A", "SK": "1"}, if_not_exists=True) is True
    assert ddb.put_item({"PK": "A", "SK": "1"}, if_not_exists=True) is False
    assert ddb.get_item("A", "1", consistent_read=True) == {"PK": "A", "SK": "1"}
    assert ddb.increment_counter("RATE#1", "HOUR#1", 3600) == 1
    ddb.delete_item("A", "1")
    assert ddb.get_item("A", "1") is None

    # S3 fake client
    class _FakeS3Client:
        def __init__(self) -> None:
            self.objs: dict[str, bytes] = {}

        def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> None:
            self.objs[Key] = Body

        def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
            if Key not in self.objs:
                err: Any = Exception("NoSuchKey")
                err.response = {"Error": {"Code": "NoSuchKey"}}
                raise err
            return {"Body": io.BytesIO(self.objs[Key])}

    s3 = BotoS3Store("bucket", client=_FakeS3Client())
    s3.put_text("k.txt", "hello")
    assert s3.get_text("k.txt") == "hello"
    assert s3.get_text("missing.txt") is None

    # Bedrock fake client
    class _FakeBedrockRuntime:
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            return {"output": {"message": {"content": [{"text": '{"ok": true}'}]}}}

        def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
            return {"body": io.BytesIO(json.dumps({"embedding": [0.1, 0.2]}).encode())}

        def apply_guardrail(self, **kwargs: Any) -> dict[str, Any]:
            return {"action": "NONE"}

    br = BotoBedrockClient(
        model_id="test-model",
        embedding_model_id="test-embed",
        guardrail_id="gr-1",
        client=_FakeBedrockRuntime(),
    )
    assert br.invoke_json("sys", "user") == {"ok": True}
    assert br.embed("hi") == [0.1, 0.2]
    assert br.apply_guardrail("hi") == {"action": "NONE"}


@pytest.mark.unit
def test_github_rest_client_and_app_jwt() -> None:
    pem = _generate_rsa_pem()
    jwt_token = create_github_app_jwt("12345", pem)
    assert len(jwt_token.split(".")) == 3

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/9/access_tokens":
            return httpx.Response(201, json={"token": "ghs_test_install_token"})
        if request.url.path == "/repos/org/repo/pulls/1/files":
            return httpx.Response(
                200,
                json=[
                    {"filename": "README.md", "status": "modified", "additions": 2, "deletions": 1}
                ],
            )
        if request.url.path == "/repos/org/repo/collaborators/alice/permission":
            return httpx.Response(200, json={"permission": "admin"})
        if request.url.path == "/repos/org/repo/commits/sha1/check-runs":
            return httpx.Response(
                200, json={"check_runs": [{"status": "completed", "conclusion": "success"}]}
            )
        if request.url.path == "/repos/org/repo/commits/sha1/status":
            return httpx.Response(200, json={"statuses": []})
        if request.url.path == "/repos/org/repo/issues/1/comments":
            return httpx.Response(201, json={"id": 42})
        if request.url.path == "/repos/org/repo/issues/1/labels":
            return httpx.Response(200, json=[{"name": "bug"}])
        if request.url.path == "/repos/org/repo/pulls/1/merge":
            return httpx.Response(200, json={"sha": "merged123"})
        return httpx.Response(404, json={"message": "not found"})

    transport = httpx.MockTransport(_handler)
    install_tok = mint_installation_token("12345", pem, 9, transport=transport)
    assert install_tok == "ghs_test_install_token"

    gh = GitHubRESTClient(install_tok, transport=transport)
    try:
        files = gh.get_pr_files("org/repo", 1)
        assert len(files) == 1 and files[0].filename == "README.md"
        assert gh.get_user_permission("org/repo", "alice") == "admin"
        assert gh.get_combined_ci_status("org/repo", "sha1") == "pass"
        assert gh.post_comment("org/repo", 1, "hi")["id"] == 42
        assert gh.add_labels("org/repo", 1, ["bug"]) == ["bug"]
        assert gh.merge_pull_request("org/repo", 1, expected_sha="sha1")["sha"] == "merged123"
    finally:
        gh.close()
