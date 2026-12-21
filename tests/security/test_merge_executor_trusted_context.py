"""Security regression tests for Milestone 2: trusted context loading in MergeExecutorFn."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from core.config import Config
from core.ddb import (
    InMemoryDynamoDBStore,
    ack_key,
    active_incident_key,
    active_session_key,
    breaker_key,
    repo_meta_key,
    session_key,
    verdict_key,
)
from core.models import Classification, Evidence, FileChange, MergeJob, PRFacts, RepoState
from core.rate_limit import RateLimiter
from core.s3 import InMemoryObjectStore
from functions.merge_executor.handler import execute_merge, lambda_handler


def _seed_trusted_merge_env(
    store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    cfg: Config,
    *,
    repo_id: str = "42",
    installation_id: int = 77,
    session_id: str = "s1",
    pr_number: int = 9,
    head_sha: str = "sha-ok",
    status: str = "active",
    config_s3_key: str | None = None,
) -> str:
    meta_pk, meta_sk = repo_meta_key(repo_id)
    store.put_item(
        {
            "PK": meta_pk,
            "SK": meta_sk,
            "repo_id": repo_id,
            "full_name": "org/repo",
            "installation_id": installation_id,
        }
    )
    a_pk, a_sk = active_session_key(repo_id)
    store.put_item({"PK": a_pk, "SK": a_sk, "session_id": session_id})
    key = (
        f"config-snapshots/{repo_id}/{session_id}.json"
        if config_s3_key is None
        else config_s3_key
    )
    s_pk, s_sk = session_key(repo_id, session_id)
    store.put_item(
        {
            "PK": s_pk,
            "SK": s_sk,
            "session_id": session_id,
            "repo_id": repo_id,
            "status": status,
            "config_s3_key": key,
        }
    )
    if key and key.startswith(f"config-snapshots/{repo_id}/"):
        object_store.put_text(
            key, cfg.model_dump_json(indent=2), content_type="application/json"
        )
    ak_pk, ak_sk = ack_key(repo_id, pr_number, "maintainer")
    store.put_item(
        {
            "PK": ak_pk,
            "SK": ak_sk,
            "user": "maintainer",
            "head_sha": head_sha,
            "at": "2026-01-01T00:00:00+00:00",
        }
    )
    v_pk, v_sk = verdict_key(repo_id, "pr", pr_number, "01TESTVERDICT000000000000")
    store.put_item(
        {
            "PK": v_pk,
            "SK": v_sk,
            "verdict_id": "01TESTVERDICT000000000000",
            "verdict": "clean",
            "head_sha": head_sha,
            "trust_tier": "trusted",
        }
    )
    return key


def _base_event(
    *,
    repo_id: str = "42",
    installation_id: int = 77,
    pr_number: int = 9,
    head_sha: str = "sha-ok",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "repo_full_name": "org/repo",
        "installation_id": installation_id,
        "job": {
            "job_id": "j1",
            "repo_id": repo_id,
            "pr_number": pr_number,
            "verified_sha": head_sha,
            "veto_until": datetime.now(UTC).isoformat(),
        },
        "facts": {
            "number": pr_number,
            "base_sha": "base-0",
            "head_sha": head_sha,
            "files": [{"filename": "README.md", "additions": 2}],
            "additions": 2,
            "trust_tier": "trusted",
            "guard_verdict": "clean",
        },
        "classification": {"type": "docs", "size_tier": "xs", "risk_level": "low"},
        "evidence": [{"kind": "ci", "status": "pass", "head_sha": head_sha}],
    }
    if extra:
        event.update(extra)
    return event


def _invoke_with_fakes(
    monkeypatch: pytest.MonkeyPatch,
    event: dict[str, Any],
    store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> tuple[dict[str, Any], bool]:
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")
    mint_called = False

    def _fake_mint(*args: Any, **kwargs: Any) -> str:
        nonlocal mint_called
        mint_called = True
        return "ghs_tok"

    fake_gh.close = lambda: None
    if 9 not in fake_gh._pull_requests:
        fake_gh._pull_requests[9] = {
            "number": 9,
            "head": {"sha": "sha-ok"},
            "base": {"sha": "base-0"},
            "author_association": "OWNER",
        }
    if not fake_gh._files:
        fake_gh._files = [FileChange(filename="README.md", additions=2)]
    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch("core.github_client.mint_installation_token", side_effect=_fake_mint),
        patch("core.github_client.GitHubRESTClient", return_value=fake_gh),
    ):
        resp = lambda_handler(event, None)
    return resp, mint_called


@pytest.mark.security
def test_caller_permissive_config_cannot_override_restrictive_s3_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    restrictive = example_config.model_copy(deep=True)
    restrictive.merge_policy.enabled = False
    _seed_trusted_merge_env(ddb_store, object_store, restrictive)

    permissive = example_config.model_copy(deep=True)
    permissive.merge_policy.enabled = True
    event = _base_event(extra={"config": permissive.model_dump(mode="json")})

    resp, _ = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "master_switch"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize("ended", [False, True])
def test_caller_active_state_cannot_override_missing_or_ended_session(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    ended: bool,
) -> None:
    if ended:
        _seed_trusted_merge_env(ddb_store, object_store, example_config, status="ended")
    else:
        meta_pk, meta_sk = repo_meta_key("42")
        ddb_store.put_item(
            {
                "PK": meta_pk,
                "SK": meta_sk,
                "repo_id": "42",
                "full_name": "org/repo",
                "installation_id": 77,
            }
        )
    event = _base_event(extra={"state": {"session_active": True, "incident_level": 0}})

    resp, mint_called = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "session_inactive"
    assert mint_called is False
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize("incident_repo", ["42", "global"])
def test_caller_incident_level_cannot_override_persisted_incident(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    incident_repo: str,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_trusted_merge_env(ddb_store, object_store, cfg)
    i_pk, i_sk = active_incident_key(incident_repo)
    ddb_store.put_item({"PK": i_pk, "SK": i_sk, "level": 2})

    event = _base_event(extra={"state": {"session_active": True, "incident_level": 0}})
    resp, _ = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "incident"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize(
    "breaker_row",
    [
        {"tripped": True},
        {"tripped": "yes"},
        {"status": "unknown"},
    ],
)
def test_caller_breaker_state_cannot_override_tripped_or_malformed_breaker(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    breaker_row: dict[str, Any],
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_trusted_merge_env(ddb_store, object_store, cfg)
    b_pk, b_sk = breaker_key("42")
    ddb_store.put_item({"PK": b_pk, "SK": b_sk, **breaker_row})

    event = _base_event(extra={"state": {"session_active": True, "breaker_tripped": False}})
    resp, _ = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "circuit_breaker"
    assert fake_gh.merges == []


@pytest.mark.security
def test_caller_zero_merge_count_cannot_bypass_persisted_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    cfg.limits.merges_per_hour = 2
    _seed_trusted_merge_env(ddb_store, object_store, cfg)
    limiter = RateLimiter(ddb_store)
    limiter.check_and_increment("42", "merge", 2)
    limiter.check_and_increment("42", "merge", 2)

    event = _base_event(extra={"state": {"session_active": True, "merges_this_hour": 0}})
    resp, _ = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "rate_limit"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize("case", ["missing", "malformed", "inaccessible", "cross_repo", "traverse"])
def test_invalid_or_unavailable_config_snapshot_blocks_merge_without_minting_token(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    case: str,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    if case == "cross_repo":
        _seed_trusted_merge_env(
            ddb_store, object_store, cfg, config_s3_key="config-snapshots/99/s1.json"
        )
    elif case == "traverse":
        _seed_trusted_merge_env(
            ddb_store, object_store, cfg, config_s3_key="config-snapshots/42/../99/s1.json"
        )
    else:
        key = _seed_trusted_merge_env(ddb_store, object_store, cfg)
        if case == "missing":
            object_store._objects.pop(key, None)
        elif case == "malformed":
            object_store.put_text(key, "{not-valid-json", content_type="application/json")
        elif case == "inaccessible":

            def _boom(_key: str) -> str:
                raise OSError("S3 access denied")

            object_store.get_text = _boom  # type: ignore[method-assign]

    event = _base_event(extra={"config": cfg.model_dump(mode="json")})
    resp, mint_called = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "config_unavailable"
    assert mint_called is False
    assert fake_gh.merges == []


@pytest.mark.security
def test_missing_config_and_state_fields_succeed_with_trusted_sources(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_trusted_merge_env(ddb_store, object_store, cfg)

    event = _base_event()
    assert "config" not in event and "state" not in event

    resp, mint_called = _invoke_with_fakes(monkeypatch, event, ddb_store, object_store, fake_gh)
    assert resp["ok"] is True
    assert resp["merged"] is True
    assert mint_called is True
    assert fake_gh.merges == [("org/repo", 9, "sha-ok")]


@pytest.mark.security
def test_rate_limit_reservation_prevents_concurrent_over_limit_merges(
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    cfg.limits.merges_per_hour = 1

    def _run_pr(pr_number: int) -> Any:
        ak_pk, ak_sk = ack_key("42", pr_number, "maintainer")
        ddb_store.put_item(
            {
                "PK": ak_pk,
                "SK": ak_sk,
                "user": "maintainer",
                "head_sha": "sha-ok",
                "at": "2026-01-01T00:00:00+00:00",
            }
        )
        return execute_merge(
            repo_full_name="org/repo",
            job=MergeJob(
                job_id=f"j-{pr_number}",
                repo_id="42",
                pr_number=pr_number,
                verified_sha="sha-ok",
                veto_until=datetime.now(UTC),
            ),
            facts=PRFacts(
                number=pr_number,
                base_sha="base-0",
                head_sha="sha-ok",
                files=[FileChange(filename="README.md", additions=2)],
                additions=2,
                trust_tier="trusted",
                guard_verdict="clean",
            ),
            cls=Classification(type="docs", size_tier="xs", risk_level="low"),
            evidence=[Evidence(kind="ci", status="pass", head_sha="sha-ok")],
            cfg=cfg,
            # Simulate two concurrent workers that both observed merges_this_hour=0 before locking
            state=RepoState(session_active=True, merges_this_hour=0),
            gh_write=fake_gh,
            store=ddb_store,
        )

    first = _run_pr(10)
    second = _run_pr(11)
    assert first.merged is True
    assert second.merged is False
    assert second.decision.rule == "rate_limit"
    assert len(fake_gh.merges) == 1
    assert ddb_store.get_item("ITEM#42#PR#11", "MERGE#LOCK") is None


@pytest.mark.security
def test_merge_executor_iam_scopes_s3_get_object_to_config_snapshots() -> None:
    raw = Path("infra/template.yaml").read_text(encoding="utf-8")

    class _CfnLoader(yaml.SafeLoader):
        pass

    def _cfn_tag(loader: yaml.Loader, tag_suffix: str, node: yaml.Node) -> Any:
        if isinstance(node, yaml.ScalarNode):
            return loader.construct_scalar(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        return loader.construct_mapping(node)

    _CfnLoader.add_multi_constructor("!", _cfn_tag)
    doc = yaml.load(raw, Loader=_CfnLoader)  # noqa: S506 - custom SafeLoader subclass
    policies = doc["Resources"]["MergeExecutorFn"]["Properties"]["Policies"]
    s3_stmts = [
        p["Statement"]
        for p in policies
        if isinstance(p, dict)
        and "Statement" in p
        and "s3:" in str(p["Statement"].get("Action", ""))
    ]
    assert len(s3_stmts) == 1
    assert s3_stmts[0]["Effect"] == "Allow"
    assert s3_stmts[0]["Action"] == "s3:GetObject"
    assert s3_stmts[0]["Resource"] == "${ArtifactsBucket.Arn}/config-snapshots/*"
