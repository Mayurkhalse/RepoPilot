"""Security regression tests for Milestone 3: authoritative PR/CI/verdict reconstruction."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from core.config import Config
from core.ddb import (
    InMemoryDynamoDBStore,
    ack_key,
    active_session_key,
    repo_meta_key,
    session_key,
    verdict_key,
)
from core.errors import ExternalServiceError
from core.github_client import GitHubRESTClient
from core.models import CombinedGuardVerdict, FileChange
from core.s3 import InMemoryObjectStore
from functions.event_processor.handler import persist_verdict
from functions.merge_executor.handler import lambda_handler


def _seed_base(
    store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    cfg: Config,
    *,
    repo_id: str = "42",
    full_name: str = "org/repo",
    installation_id: int = 77,
    pr_number: int = 9,
    head_sha: str = "sha-live",
    verdict: str | None = "clean",
    verdict_sha: str | None = "sha-live",
) -> None:
    store.put_item(
        {
            "PK": repo_meta_key(repo_id)[0],
            "SK": repo_meta_key(repo_id)[1],
            "repo_id": repo_id,
            "full_name": full_name,
            "installation_id": installation_id,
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
    if verdict is not None:
        v_pk, v_sk = verdict_key(repo_id, "pr", pr_number, "01VERDICT0000000000000000")
        row: dict[str, Any] = {
            "PK": v_pk,
            "SK": v_sk,
            "verdict_id": "01VERDICT0000000000000000",
            "verdict": verdict,
            "trust_tier": "trusted",
        }
        if verdict_sha is not None:
            row["head_sha"] = verdict_sha
        store.put_item(row)


def _event(
    *,
    repo_full_name: str = "org/repo",
    repo_id: str = "42",
    installation_id: int = 77,
    job_pr_number: int = 9,
    facts_pr_number: int = 9,
    verified_sha: str = "sha-live",
    head_sha: str = "sha-live",
    classification_type: str = "docs",
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "repo_full_name": repo_full_name,
        "installation_id": installation_id,
        "job": {
            "job_id": "j1",
            "repo_id": repo_id,
            "pr_number": job_pr_number,
            "verified_sha": verified_sha,
            "veto_until": datetime.now(UTC).isoformat(),
        },
        "facts": {
            "number": facts_pr_number,
            "base_sha": "base-0",
            "head_sha": head_sha,
            "files": [{"filename": "README.md", "additions": 1}],
            "additions": 1,
            "trust_tier": "trusted",
            "guard_verdict": "clean",
        },
        "classification": {"type": classification_type, "size_tier": "xs", "risk_level": "low"},
        "evidence": evidence
        if evidence is not None
        else [{"kind": "ci", "status": "pass", "head_sha": head_sha}],
    }


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    event: dict[str, Any],
    store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    gh: Any,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    monkeypatch.setenv("REPOPILOT_GITHUB_APP_ID", "12345")
    captured_perms: list[dict[str, str]] = []

    def _fake_mint(*args: Any, **kwargs: Any) -> str:
        captured_perms.append(dict(kwargs.get("permissions", {})))
        return "ghs_tok"

    gh.close = lambda: None
    with (
        patch("core.ddb.BotoDynamoDBStore", return_value=store),
        patch("core.s3.BotoS3Store", return_value=object_store),
        patch("core.secrets.get_secret_string", return_value="pem"),
        patch("core.github_client.mint_installation_token", side_effect=_fake_mint),
        patch("core.github_client.GitHubRESTClient", return_value=gh),
    ):
        resp = lambda_handler(event, None)
    return resp, captured_perms


def _configure_valid_pr(
    gh: Any,
    *,
    pr_number: int = 9,
    head_sha: str = "sha-live",
    author_association: str = "OWNER",
    files: list[FileChange] | None = None,
    ci_status: str = "pass",
) -> None:
    gh._pull_requests[pr_number] = {
        "number": pr_number,
        "head": {"sha": head_sha},
        "base": {"sha": "base-0"},
        "author_association": author_association,
    }
    gh._files = files if files is not None else [FileChange(filename="README.md", additions=2)]
    gh._ci_status = ci_status


@pytest.mark.security
@pytest.mark.parametrize("ci_state", ["fail", "pending", "error"])
def test_fabricated_ci_pass_rejected_for_failed_pending_or_missing_checks(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    ci_state: str,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    _configure_valid_pr(fake_gh, ci_status=ci_state)

    resp, perms = _invoke(monkeypatch, _event(), ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "evidence_missing"
    assert perms[0]["checks"] == "read"
    assert perms[0]["statuses"] == "read"
    assert perms[0]["metadata"] == "read"
    assert fake_gh.merges == []


@pytest.mark.security
def test_omitted_protected_files_and_downgraded_classification_blocked(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    _configure_valid_pr(
        fake_gh,
        files=[FileChange(filename=".github/workflows/deploy.yml", additions=5)],
    )

    resp, _ = _invoke(
        monkeypatch, _event(classification_type="docs"), ddb_store, object_store, fake_gh
    )
    assert resp["merged"] is False
    assert resp["rule"] == "hard_floor.paths"
    assert fake_gh.merges == []


@pytest.mark.security
def test_incomplete_pr_file_pagination_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    _configure_valid_pr(fake_gh)

    def _fail_files(_repo: str, _num: int) -> list[FileChange]:
        raise ExternalServiceError("pagination cap exceeded")

    fake_gh.get_pr_files = _fail_files
    resp, _ = _invoke(monkeypatch, _event(), ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "github_read_failed"
    assert fake_gh.merges == []


@pytest.mark.security
def test_forged_trusted_tier_rejected(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    _configure_valid_pr(fake_gh, author_association="FIRST_TIME_CONTRIBUTOR")

    resp, _ = _invoke(monkeypatch, _event(), ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "hard_floor.trust"
    assert fake_gh.merges == []


@pytest.mark.security
@pytest.mark.parametrize(
    ("verdict", "verdict_sha", "expected_rule"),
    [
        ("blocked", "sha-live", "hard_floor.verdict"),
        (None, None, "guard_verdict_unavailable"),
        ("clean", None, "guard_verdict_stale"),
        ("clean", "sha-old", "guard_verdict_stale"),
    ],
)
def test_guard_verdict_enforced_and_stale_or_missing_rejected(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
    verdict: str | None,
    verdict_sha: str | None,
    expected_rule: str,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg, verdict=verdict, verdict_sha=verdict_sha)
    _configure_valid_pr(fake_gh)

    resp, _ = _invoke(monkeypatch, _event(), ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == expected_rule
    assert fake_gh.merges == []


@pytest.mark.security
def test_repo_full_name_mismatch_and_pr_number_mismatch_rejected(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg, full_name="org/repo")
    _configure_valid_pr(fake_gh)

    mismatch_repo, perms = _invoke(
        monkeypatch,
        _event(repo_full_name="org/other-repo"),
        ddb_store,
        object_store,
        fake_gh,
    )
    assert mismatch_repo["ok"] is False
    assert mismatch_repo["error"] == "repo_identity_mismatch"
    assert perms == []
    assert fake_gh.merges == []

    mismatch_pr, perms2 = _invoke(
        monkeypatch,
        _event(job_pr_number=9, facts_pr_number=10),
        ddb_store,
        object_store,
        fake_gh,
    )
    assert mismatch_pr["ok"] is False
    assert mismatch_pr["error"] == "pr_number_mismatch"
    assert perms2 == []
    assert fake_gh.merges == []


@pytest.mark.security
def test_forged_verified_sha_and_github_read_failure_rejected(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    _configure_valid_pr(fake_gh, head_sha="sha-live")

    bad_sha, _ = _invoke(
        monkeypatch,
        _event(verified_sha="sha-old", head_sha="sha-old"),
        ddb_store,
        object_store,
        fake_gh,
    )
    assert bad_sha["merged"] is False
    assert bad_sha["rule"] == "sha_mismatch"
    assert fake_gh.merges == []

    def _boom_pr(_repo: str, _num: int) -> dict[str, Any]:
        raise ExternalServiceError("502 Bad Gateway")

    fake_gh.get_pull_request = _boom_pr
    api_err, _ = _invoke(monkeypatch, _event(), ddb_store, object_store, fake_gh)
    assert api_err["merged"] is False
    assert api_err["rule"] == "github_read_failed"
    assert fake_gh.merges == []


@pytest.mark.security
def test_caller_non_ci_evidence_ignored(
    monkeypatch: pytest.MonkeyPatch,
    example_config: Config,
    ddb_store: InMemoryDynamoDBStore,
    object_store: InMemoryObjectStore,
    fake_gh: Any,
) -> None:
    cfg = example_config.model_copy(deep=True)
    cfg.merge_policy.enabled = True
    _seed_base(ddb_store, object_store, cfg)
    # Non-docs small edit triggers small_fix rule which requires generated_tests
    _configure_valid_pr(
        fake_gh,
        files=[FileChange(filename="src/util.py", status="modified", additions=2)],
    )
    ev = [
        {"kind": "ci", "status": "pass", "head_sha": "sha-live"},
        {"kind": "generated_tests", "status": "pass", "head_sha": "sha-live"},
    ]
    resp, _ = _invoke(monkeypatch, _event(evidence=ev), ddb_store, object_store, fake_gh)
    assert resp["merged"] is False
    assert resp["rule"] == "evidence_missing"
    assert "generated_tests" in str(resp["reason"])
    assert fake_gh.merges == []


@pytest.mark.unit
def test_persist_verdict_stores_head_sha_and_combined_ci_handles_check_runs_and_statuses(
    ddb_store: InMemoryDynamoDBStore,
) -> None:
    vid = persist_verdict(
        ddb_store,
        "42",
        "pr",
        9,
        CombinedGuardVerdict(verdict="clean", score=0.0, trust_tier="trusted"),
        head_sha="sha-abc",
    )
    pk, sk = verdict_key("42", "pr", 9, vid)
    row = ddb_store.get_item(pk, sk)
    assert row is not None and row["head_sha"] == "sha-abc"

    def _make_client(check_runs: list[dict[str, Any]], status_body: dict[str, Any]) -> Any:
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/check-runs"):
                return httpx.Response(200, json={"check_runs": check_runs})
            return httpx.Response(200, json=status_body)

        return GitHubRESTClient("tok", transport=httpx.MockTransport(_handler))

    # Pending check run -> pending
    c1 = _make_client([{"status": "in_progress", "conclusion": None}], {"statuses": []})
    try:
        assert c1.get_combined_ci_status("org/repo", "sha-abc") == "pending"
    finally:
        c1.close()

    # Legacy status failure overrides passing check run -> fail
    c2 = _make_client(
        [{"status": "completed", "conclusion": "success"}],
        {"state": "failure", "statuses": [{"context": "ci"}]},
    )
    try:
        assert c2.get_combined_ci_status("org/repo", "sha-abc") == "fail"
    finally:
        c2.close()

    # Both empty -> error (never pass)
    c3 = _make_client([], {"statuses": []})
    try:
        assert c3.get_combined_ci_status("org/repo", "sha-abc") == "error"
    finally:
        c3.close()

    # Passing legacy status with no check runs -> pass
    c4 = _make_client([], {"state": "success", "statuses": [{"context": "legacy-ci"}]})
    try:
        assert c4.get_combined_ci_status("org/repo", "sha-abc") == "pass"
    finally:
        c4.close()


@pytest.mark.security
@pytest.mark.parametrize(
    ("page2_run", "expected"),
    [
        ({"status": "completed", "conclusion": "failure"}, "fail"),
        ({"status": "in_progress", "conclusion": None}, "pending"),
        ({"status": "completed", "conclusion": "success"}, "pass"),
    ],
)
def test_check_runs_pagination_processes_all_pages(
    page2_run: dict[str, Any], expected: str
) -> None:
    seen_per_page: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/check-runs"):
            if request.url.params.get("page") == "1":
                seen_per_page.append(request.url.params.get("per_page", ""))
                return httpx.Response(
                    200,
                    json={
                        "total_count": 2,
                        "check_runs": [{"status": "completed", "conclusion": "success"}],
                    },
                    headers={
                        "Link": (
                            "<https://api.github.com/repos/org/repo/commits/sha-abc/"
                            'check-runs?per_page=100&page=2>; rel="next"'
                        )
                    },
                )
            return httpx.Response(
                200,
                json={"total_count": 2, "check_runs": [page2_run]},
            )
        return httpx.Response(200, json={"statuses": []})

    client = GitHubRESTClient("tok", transport=httpx.MockTransport(_handler))
    try:
        assert client.get_combined_ci_status("org/repo", "sha-abc") == expected
    finally:
        client.close()
    assert seen_per_page == ["100"]


@pytest.mark.security
@pytest.mark.parametrize("mode", ["page2_error", "total_count_short", "cap_exceeded"])
def test_check_runs_pagination_fails_closed(mode: str) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/check-runs"):
            page = request.url.params.get("page", "1")
            if mode == "page2_error":
                if page == "1":
                    return httpx.Response(
                        200,
                        json={
                            "total_count": 2,
                            "check_runs": [{"status": "completed", "conclusion": "success"}],
                        },
                        headers={
                            "Link": (
                                "<https://api.github.com/repos/org/repo/commits/sha-abc/"
                                'check-runs?per_page=100&page=2>; rel="next"'
                            )
                        },
                    )
                return httpx.Response(502, json={"message": "bad gateway"})
            if mode == "total_count_short":
                return httpx.Response(
                    200,
                    json={
                        "total_count": 5,
                        "check_runs": [{"status": "completed", "conclusion": "success"}],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "total_count": 5,
                    "check_runs": [{"status": "completed", "conclusion": "success"}],
                },
                headers={
                    "Link": (
                        "<https://api.github.com/repos/org/repo/commits/sha-abc/"
                        f'check-runs?per_page=100&page={int(page) + 1}>; rel="next"'
                    )
                },
            )
        return httpx.Response(200, json={"statuses": []})

    client = GitHubRESTClient("tok", transport=httpx.MockTransport(_handler))
    try:
        assert client.get_combined_ci_status("org/repo", "sha-abc", max_pages=2) == "error"
    finally:
        client.close()
