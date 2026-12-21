"""Security regression tests for Milestone 4 remediation (M4-01 through M4-07)."""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Barrier, Thread
from typing import Any
from unittest.mock import patch

import pytest

from core.config import Config
from core.ddb import (
    BotoDynamoDBStore,
    InMemoryDynamoDBStore,
    ack_key,
    active_incident_key,
    active_session_key,
    breaker_key,
    item_key,
    repo_meta_key,
    session_key,
    verdict_key,
)
from core.errors import ExternalServiceError
from core.models import Classification, Evidence, FileChange, MergeJob, PRFacts, RepoState
from core.s3 import InMemoryObjectStore
from functions.merge_executor.handler import execute_merge, lambda_handler


def _seed_all(
    store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    cfg: Config,
    *,
    repo_id: str = "42",
    pr_number: int = 9,
    head_sha: str = "sha-live",
    verdict: str = "clean",
    with_ack: bool = True,
) -> None:
    store.put_item(
        {
            "PK": repo_meta_key(repo_id)[0],
            "SK": repo_meta_key(repo_id)[1],
            "repo_id": repo_id,
            "full_name": "org/repo",
            "installation_id": 77,
        }
    )
    a_pk, a_sk = active_session_key(repo_id)
    store.put_item({"PK": a_pk, "SK": a_sk, "session_id": "s1"})
    cfg_key = f"config-snapshots/{repo_id}/s1.json"
    s_pk, s_sk = session_key(repo_id, "s1")
    store.put_item(
        {
            "PK": s_pk,
            "SK": s_sk,
            "session_id": "s1",
            "repo_id": repo_id,
            "status": "active",
            "config_s3_key": cfg_key,
        }
    )
    object_store.put_text(cfg_key, cfg.model_dump_json(indent=2), content_type="application/json")
    v_pk, v_sk = verdict_key(repo_id, "pr", pr_number, "01V0000000000000000000000")
    store.put_item(
        {
            "PK": v_pk,
            "SK": v_sk,
            "verdict_id": "01V0000000000000000000000",
            "verdict": verdict,
            "head_sha": head_sha,
            "trust_tier": "trusted",
        }
    )
    if with_ack:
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


def _merge_args(
    cfg: Config,
    *,
    job_id: str = "j1",
    pr_number: int = 9,
    head_sha: str = "sha-live",
) -> dict[str, Any]:
    return {
        "repo_full_name": "org/repo",
        "job": MergeJob(
            job_id=job_id,
            repo_id="42",
            pr_number=pr_number,
            verified_sha=head_sha,
            veto_until=datetime.now(UTC),
        ),
        "facts": PRFacts(
            number=pr_number,
            base_sha="base-0",
            head_sha=head_sha,
            files=[FileChange(filename="README.md", additions=2)],
            additions=2,
            trust_tier="trusted",
            guard_verdict="clean",
        ),
        "cls": Classification(type="docs", size_tier="xs", risk_level="low"),
        "evidence": [Evidence(kind="ci", status="pass", head_sha=head_sha)],
        "cfg": cfg,
        "state": RepoState(session_active=True),
    }


def _lambda_event(
    *,
    pr_number: int = 9,
    head_sha: str = "sha-live",
) -> dict[str, Any]:
    return {
        "repo_full_name": "org/repo",
        "installation_id": 77,
        "job": {
            "job_id": "j1",
            "repo_id": "42",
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


@pytest.mark.security
def test_m403_lock_ownership_conditioned_delete_in_memory_and_boto() -> None:
    store = InMemoryDynamoDBStore()
    store.put_item({"PK": "ITEM#42#PR#9", "SK": "MERGE#LOCK", "job_id": "owner-1"})

    # Different owner cannot delete
    with pytest.raises(ExternalServiceError):
        store.delete_item("ITEM#42#PR#9", "MERGE#LOCK", expected_job_id="owner-2")
    assert store.get_item("ITEM#42#PR#9", "MERGE#LOCK") is not None

    # Correct owner deletes
    store.delete_item("ITEM#42#PR#9", "MERGE#LOCK", expected_job_id="owner-1")
    assert store.get_item("ITEM#42#PR#9", "MERGE#LOCK") is None

    # Missing lock fails conditional delete safely
    with pytest.raises(ExternalServiceError):
        store.delete_item("ITEM#42#PR#9", "MERGE#LOCK", expected_job_id="owner-1")

    # Malformed lock lacking job_id cannot be deleted with expected_job_id
    store.put_item({"PK": "ITEM#42#PR#9", "SK": "MERGE#LOCK", "status": "merging"})
    with pytest.raises(ExternalServiceError):
        store.delete_item("ITEM#42#PR#9", "MERGE#LOCK", expected_job_id="owner-1")
    assert store.get_item("ITEM#42#PR#9", "MERGE#LOCK") is not None

    # BotoDynamoDBStore sends ConditionExpression and maps ConditionalCheckFailedException
    captured: list[dict[str, Any]] = []

    class _CondError(Exception):
        response = {"Error": {"Code": "ConditionalCheckFailedException"}}

    class _FakeTable:
        def delete_item(self, **kwargs: Any) -> None:
            captured.append(kwargs)
            if kwargs["ExpressionAttributeValues"][":expected_job_id"] == "wrong":
                raise _CondError("cond failed")

    class _FakeResource:
        def Table(self, name: str) -> _FakeTable:
            return _FakeTable()

    boto_store = BotoDynamoDBStore("tbl", resource=_FakeResource())
    with pytest.raises(ExternalServiceError, match="lock owner mismatch"):
        boto_store.delete_item("p", "MERGE#LOCK", expected_job_id="wrong")
    assert captured[0]["ConditionExpression"] == "job_id = :expected_job_id"
    boto_store.delete_item("p", "MERGE#LOCK", expected_job_id="right")
    assert captured[1]["ExpressionAttributeValues"] == {":expected_job_id": "right"}


@pytest.mark.security
def test_m402_stale_and_uncertain_locks_block_duplicate_execution(
    example_config: Config, ddb_store: InMemoryDynamoDBStore, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    ddb_store.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )
    for status in ("merging", "uncertain_external_outcome"):
        ddb_store.put_item(
            {
                "PK": "ITEM#42#PR#9",
                "SK": "MERGE#LOCK",
                "job_id": "old-job",
                "head_sha": "sha-live",
                "status": status,
                "claimed_at": "2020-01-01T00:00:00+00:00",
            }
        )
        res = execute_merge(**_merge_args(cfg, job_id="new-job"), gh_write=fake_gh, store=ddb_store)
        assert res.merged is False
        assert res.decision.rule == "merge_lock_contended"
    assert fake_gh.merges == []


@pytest.mark.security
def test_m404_confirmed_merge_persistence_failure_and_uncertain_external_outcome(
    example_config: Config, fake_gh: Any
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True

    class _FailFinalWriteStore(InMemoryDynamoDBStore):
        def put_item(self, item: dict[str, Any], *, if_not_exists: bool = False) -> bool:
            if item.get("SK") == "MERGE#LOCK" and item.get("status") == "merged":
                raise RuntimeError("sensitive internal endpoint error")
            return super().put_item(item, if_not_exists=if_not_exists)

    s1 = _FailFinalWriteStore()
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    s1.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )
    res_persist_fail = execute_merge(**_merge_args(cfg), gh_write=fake_gh, store=s1)
    assert res_persist_fail.merged is True
    assert res_persist_fail.uncertain_outcome is True
    assert res_persist_fail.decision.rule == "merged_status_persist_failed"
    assert "sensitive" not in res_persist_fail.decision.reason
    assert s1.get_item("ITEM#42#PR#9", "MERGE#LOCK") is not None
    assert len(fake_gh.merges) == 1

    # Ambiguous GitHub merge failure preserves uncertain_external_outcome and never retries
    s2 = InMemoryDynamoDBStore()
    s2.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )

    class _TimeoutGH:
        calls = 0

        def merge_pull_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            raise TimeoutError("secret upstream host")

    gh_t = _TimeoutGH()
    r1 = execute_merge(**_merge_args(cfg), gh_write=gh_t, store=s2)  # type: ignore[arg-type]
    assert r1.merged is False
    assert r1.uncertain_outcome is True
    assert r1.decision.rule == "external_merge_uncertain"
    assert "secret" not in r1.decision.reason
    assert gh_t.calls == 1
    assert s2.get_item("ITEM#42#PR#9", "MERGE#LOCK")["status"] == "uncertain_external_outcome"  # type: ignore[index]

    r2 = execute_merge(**_merge_args(cfg, job_id="j2"), gh_write=gh_t, store=s2)  # type: ignore[arg-type]
    assert r2.merged is False and r2.decision.rule == "merge_lock_contended"
    assert gh_t.calls == 1


@pytest.mark.security
@pytest.mark.parametrize(
    ("trigger", "expected_rule"),
    [
        ("session", "session_inactive"),
        ("incident", "incident"),
        ("breaker", "circuit_breaker"),
        ("rescreen", "rescreen_required"),
        ("veto", "vetoed"),
    ],
)
def test_m405_post_lock_safety_rechecks_block_and_release_lock(
    example_config: Config,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    trigger: str,
    expected_rule: str,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True

    class _MutateAfterLockStore(InMemoryDynamoDBStore):
        def put_item(self, item: dict[str, Any], *, if_not_exists: bool = False) -> bool:
            ok = super().put_item(item, if_not_exists=if_not_exists)
            if ok and item.get("SK") == "MERGE#LOCK" and item.get("status") == "merging":
                if trigger == "session":
                    self.delete_item(*active_session_key("42"))
                elif trigger == "incident":
                    i_pk, i_sk = active_incident_key("global")
                    super().put_item({"PK": i_pk, "SK": i_sk, "level": 2})
                elif trigger == "breaker":
                    b_pk, b_sk = breaker_key("42")
                    super().put_item({"PK": b_pk, "SK": b_sk, "tripped": True})
                elif trigger == "rescreen":
                    p_pk, p_sk = item_key("42", "pr", 9)
                    super().put_item({"PK": p_pk, "SK": p_sk, "requires_rescreen": True})
                elif trigger == "veto":
                    super().put_item(
                        {"PK": "ITEM#42#PR#9", "SK": "VETO#ACTIVE", "vetoed_by": "owner"}
                    )
            return ok

    store = _MutateAfterLockStore()
    _seed_all(store, object_store, cfg)
    res = execute_merge(
        **_merge_args(cfg),
        gh_write=fake_gh,
        store=store,
        require_session_record=True,
    )
    assert res.merged is False
    assert res.decision.rule == expected_rule
    assert store.get_item("ITEM#42#PR#9", "MERGE#LOCK") is None
    assert fake_gh.merges == []


@pytest.mark.security
def test_m401_write_token_minted_only_after_all_gates_pass(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")
    fake_gh._pull_requests[9] = {
        "number": 9,
        "head": {"sha": "sha-live"},
        "base": {"sha": "base-0"},
        "author_association": "OWNER",
    }
    fake_gh._files = [FileChange(filename="README.md", additions=2)]
    fake_gh.close = lambda: None

    # Unapproved PR: only read-only token minted, NEVER write token
    _seed_all(ddb_store, object_store, cfg, with_ack=False)
    minted: list[dict[str, str]] = []

    def _mint(*args: Any, **kwargs: Any) -> str:
        minted.append(dict(kwargs.get("permissions", {})))
        return "ghs_tok"

    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=ddb_store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch("core.github_client.mint_installation_token", side_effect=_mint),
        patch("core.github_client.GitHubRESTClient", return_value=fake_gh),
    ):
        denied = lambda_handler(_lambda_event(), None)
    assert denied["merged"] is False
    assert denied["rule"] == "explicit_approval_required"
    assert len(minted) == 1
    assert minted[0] == {
        "pull_requests": "read",
        "checks": "read",
        "statuses": "read",
        "metadata": "read",
    }

    # Approved PR: read token first, write token second (only right before merge)
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    ddb_store.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )
    minted.clear()
    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=ddb_store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch("core.github_client.mint_installation_token", side_effect=_mint),
        patch("core.github_client.GitHubRESTClient", return_value=fake_gh),
    ):
        ok = lambda_handler(_lambda_event(), None)
    assert ok["merged"] is True
    assert len(minted) == 2
    assert minted[0] == {
        "pull_requests": "read",
        "checks": "read",
        "statuses": "read",
        "metadata": "read",
    }
    assert minted[1] == {
        "contents": "write",
        "pull_requests": "write",
        "metadata": "read",
    }


@pytest.mark.security
def test_m407_structured_invocation_errors_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
) -> None:
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")

    assert lambda_handler("not-a-dict", None)["error"] == "invalid_event"  # type: ignore[arg-type]

    bad_event = _lambda_event()
    bad_event["job"]["pr_number"] = "not-an-int"
    assert lambda_handler(bad_event, None)["error"] == "invalid_event"

    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_all(ddb_store, object_store, cfg)

    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=ddb_store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch(
            "core.secrets.get_secret_string",
            side_effect=RuntimeError("-----BEGIN PRIVATE KEY----- SECRET"),
        ),
    ):
        sec_err = lambda_handler(_lambda_event(), None)
    assert sec_err["ok"] is False and sec_err["error"] == "secret_retrieval_failed"
    assert "PRIVATE KEY" not in str(sec_err)

    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=ddb_store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch(
            "core.github_client.mint_installation_token",
            side_effect=RuntimeError("ghs_super_secret_token"),
        ),
    ):
        tok_err = lambda_handler(_lambda_event(), None)
    assert tok_err["ok"] is False and tok_err["error"] == "token_mint_failed"
    assert "ghs_super_secret_token" not in str(tok_err)


@pytest.mark.security
def test_concurrent_lock_acquisition_allows_only_one_merge(
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    ddb_store.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )
    barrier = Barrier(2)
    results: list[Any] = []

    def _worker(jid: str) -> None:
        barrier.wait()
        results.append(
            execute_merge(**_merge_args(cfg, job_id=jid), gh_write=fake_gh, store=ddb_store)
        )

    t1 = Thread(target=_worker, args=("j1",))
    t2 = Thread(target=_worker, args=("j2",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sum(1 for r in results if r.merged) == 1
    assert sum(1 for r in results if r.decision.rule == "merge_lock_contended") == 1
    assert len(fake_gh.merges) == 1


@pytest.mark.security
def test_expected_sha_conflict_preserves_uncertain_outcome_lock(
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    ak_pk, ak_sk = ack_key("42", 9, "maintainer")
    ddb_store.put_item(
        {"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": "sha-live", "at": "t1"}
    )

    class _ConflictGH:
        def merge_pull_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise ExternalServiceError("409 Head branch was modified")

    res = execute_merge(**_merge_args(cfg), gh_write=_ConflictGH(), store=ddb_store)  # type: ignore[arg-type]
    assert res.merged is False
    assert res.uncertain_outcome is True
    assert res.decision.rule == "external_merge_uncertain"
    lock_row = ddb_store.get_item("ITEM#42#PR#9", "MERGE#LOCK")
    assert lock_row is not None and lock_row["status"] == "uncertain_external_outcome"
