"""Comprehensive tests for the approval-gated MergeExecutor PR-creation workflow."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from app.worker import build_default_processor
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.intelligence.jobs import NonRetryableJobError
from core.job_queue import JobRecord
from core.merge_executor import (
    ExecutionProposalCreate,
    InvalidStateTransitionError,
    ProposedFileChange,
    approve_execution_proposal,
    cancel_execution,
    create_execution_proposal,
    execute_merge_proposal,
    get_execution_record,
    transition_execution_state,
)
from core.s3 import InMemoryObjectStore

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BASE_SHA = "a" * 40


class _FakeQueue:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._dedup: set[str] = set()

    def send_fifo(self, *, body: str, message_group_id: str, deduplication_id: str) -> str:
        if deduplication_id in self._dedup:
            return f"dedup-{deduplication_id}"
        self._dedup.add(deduplication_id)
        self.sent.append(
            {
                "groupKey": message_group_id,
                "dedupKey": deduplication_id,
                "payload": json.loads(body),
            }
        )
        return str(len(self.sent))


class _FakeGitHubWriteClient:
    def __init__(self, *, base_sha: str = _BASE_SHA, fail_create_pr: bool = False) -> None:
        self.base_sha = base_sha
        self.fail_create_pr = fail_create_pr
        self.branches: dict[str, str] = {"main": base_sha}
        self.commits: list[dict[str, Any]] = []
        self.prs: list[dict[str, Any]] = []
        self.merge_called = False

    def get_branch_sha(self, full_name: str, branch: str) -> str:
        from core.github_client import BranchNotFoundError

        del full_name
        if branch not in self.branches:
            raise BranchNotFoundError(f"branch_not_found:{branch}")
        return self.branches[branch]

    def create_branch(self, full_name: str, branch_name: str, base_sha: str) -> dict[str, Any]:
        del full_name
        self.branches[branch_name] = base_sha
        return {"ref": f"refs/heads/{branch_name}"}

    def get_file_sha(self, full_name: str, path: str, ref: str) -> str | None:
        del full_name, path, ref
        return None

    def commit_file_change(
        self,
        full_name: str,
        *,
        path: str,
        content: str,
        message: str,
        branch: str,
        sha: str | None = None,
    ) -> dict[str, Any]:
        del full_name, content, sha
        commit_sha = f"{len(self.commits) + 1:040x}"
        self.commits.append({"path": path, "message": message, "branch": branch, "sha": commit_sha})
        return {"commit": {"sha": commit_sha}}

    def find_open_pr_by_head(self, full_name: str, head_ref: str) -> dict[str, Any] | None:
        del full_name
        branch = head_ref.split(":", 1)[-1]
        return next((p for p in self.prs if p["head"] == branch), None)

    def create_pull_request(
        self, full_name: str, *, title: str, body: str, head: str, base: str
    ) -> dict[str, Any]:
        del full_name
        if self.fail_create_pr:
            raise RuntimeError("pr_creation_failed")
        num = len(self.prs) + 1
        pr = {
            "number": num,
            "html_url": f"https://github.com/org/alpha/pull/{num}",
            "title": title,
            "body": body,
            "head": head,
            "base": base,
        }
        self.prs.append(pr)
        return pr

    def merge_pull_request(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.merge_called = True
        raise AssertionError("Auto-merge must NEVER be called!")

    def close(self) -> None:
        pass


class _FakeTokenProvider:
    def __init__(self, gh: _FakeGitHubWriteClient, *, contents_write: bool = True) -> None:
        self._gh = gh
        self._contents_write = contents_write
        self.permissions_used: list[dict[str, str]] = []

    def get_permissions(self, inst_id: int) -> dict[str, str]:
        del inst_id
        return {
            "metadata": "read",
            "contents": "write" if self._contents_write else "read",
            "pull_requests": "write",
        }

    def client(self, inst_id: int, *, permissions: dict[str, str]) -> _FakeGitHubWriteClient:
        del inst_id
        self.permissions_used.append(dict(permissions))
        return self._gh


def _sample_proposal(base_sha: str = _BASE_SHA) -> ExecutionProposalCreate:
    return ExecutionProposalCreate(
        title="Add safe helper docstring",
        summary="Improves module documentation.",
        base_branch="main",
        expected_base_sha=base_sha,
        changes=[
            ProposedFileChange(
                path="pkg/helper.py",
                content=(
                    '"""Helper module."""\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n'
                ),
                action="update",
            )
        ],
        source_ref="intel:docs",
    )


def test_default_disabled_api_auth_csrf_and_isolation() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeQueue()
    auth = InMemoryAuthStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)
    persist_installation_binding(store, repo_id="99", full_name="other/beta", installation_id=8)
    app = create_app(
        settings=AppSettings(
            _env_file=None,  # type: ignore[call-arg]
            APP_ENV="development",
            WORKER_ENABLED=False,
            REPOPILOT_LLM_PROVIDER="none",
            GITHUB_OAUTH_CLIENT_ID="cid",
            GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
            DASHBOARD_ORIGIN="http://localhost:3000",
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=queue,
        auth_store=auth,
    )
    with TestClient(app) as client:
        # Unauthenticated rejected
        assert client.get("/api/repos/42/merge-executions").status_code == 401

        # Login as alice with admin on repo 42 only
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin"},
        )
        client.get(f"/api/auth/callback?code=ok&state={state}", follow_redirects=False)
        csrf = client.get("/api/auth/me").json()["user"]["csrfToken"]
        headers = {"X-CSRF-Token": csrf}

        # Cross-repo rejected
        assert client.get("/api/repos/99/merge-executions").status_code == 403

        # Missing CSRF rejected
        assert (
            client.post(
                "/api/repos/42/merge-executions", json=_sample_proposal().model_dump()
            ).status_code
            == 403
        )

        # Create proposal allowed while disabled
        r_create = client.post(
            "/api/repos/42/merge-executions",
            json=_sample_proposal().model_dump(),
            headers=headers,
        )
        assert r_create.status_code == 200
        ex = r_create.json()["execution"]
        assert ex["status"] == "pending_approval"
        assert ex["autoMergeAllowed"] is False

        # Approve as alice (creator) is blocked by default dual-control (ME-L2)
        r_self_approve = client.post(
            f"/api/repos/42/merge-executions/{ex['execId']}/approve",
            json={"proposal_digest": ex["proposalDigest"], "note": "Self approve"},
            headers=headers,
        )
        assert r_self_approve.status_code == 400
        assert r_self_approve.json()["detail"] == "self_approval_forbidden"

        # Approve as bob (distinct maintainer) allowed while disabled
        r_login2 = client.get("/api/auth/login", follow_redirects=False)
        state2 = r_login2.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 2, "login": "bob", "avatar_url": ""},
            {"42": "admin"},
        )
        client.get(f"/api/auth/callback?code=ok2&state={state2}", follow_redirects=False)
        csrf2 = client.get("/api/auth/me").json()["user"]["csrfToken"]
        headers2 = {"X-CSRF-Token": csrf2}

        r_approve = client.post(
            f"/api/repos/42/merge-executions/{ex['execId']}/approve",
            json={"proposal_digest": ex["proposalDigest"], "note": "Looks safe"},
            headers=headers2,
        )
        assert r_approve.status_code == 200
        assert r_approve.json()["execution"]["status"] == "approved"

        # Execute blocked while MERGE_EXECUTOR_ENABLED=false
        r_exec = client.post(
            f"/api/repos/42/merge-executions/{ex['execId']}/execute",
            headers=headers2,
        )
        assert r_exec.status_code == 403
        assert r_exec.json()["detail"] == "merge_executor_disabled"
        assert queue.sent == []

        # List reports enabled=false & autoMergeAllowed=false
        r_list = client.get("/api/repos/42/merge-executions")
        assert r_list.status_code == 200
        assert r_list.json()["enabled"] is False
        assert r_list.json()["autoMergeAllowed"] is False


def test_full_lifecycle_via_worker_no_auto_merge_and_idempotent_retry() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeQueue()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)
    gh = _FakeGitHubWriteClient()
    tp = _FakeTokenProvider(gh)

    proposal = create_execution_proposal(
        store, repo_id="42", actor="alice", data=_sample_proposal()
    )
    approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=proposal["execId"],
        approver="bob",
        proposal_digest=proposal["proposalDigest"],
    )

    processor = build_default_processor(
        store=store,
        object_store=InMemoryObjectStore(),
        llm_client=None,
        github_app_id="123",
        github_app_private_key="unused",
        token_provider=tp,
        job_queue=queue,
        merge_executor_enabled=True,
    )
    processor(
        JobRecord(
            id=1,
            dedup_key="d1",
            group_key="42#merge_exec",
            payload={
                "job_type": "merge_execution",
                "repo_id": "42",
                "exec_id": proposal["execId"],
                "actor": "bob",
            },
            status="running",
            attempts=1,
            max_attempts=5,
        )
    )
    done = get_execution_record(store, "42", proposal["execId"])
    assert done is not None
    assert done["status"] == "completed"
    assert done["pullRequestNumber"] == 1
    assert done["autoMergeAllowed"] is False
    assert gh.merge_called is False
    assert len(gh.prs) == 1
    assert len(gh.commits) == 1
    assert len(done["auditLog"]) >= 6

    # Re-running the same completed execution is a no-op (no duplicate branch/commit/PR)
    execute_merge_proposal(
        store=store,
        repo_id="42",
        exec_id=proposal["execId"],
        actor="bob",
        merge_executor_enabled=True,
        gh_write_factory=lambda _r, _i: gh,
        permission_preflight=lambda _i: {"contents:write": True, "pull_requests:write": True},
    )
    assert len(gh.prs) == 1
    assert len(gh.commits) == 1


def test_security_rejections_prohibited_paths_stale_expired_modified_permissions_veto() -> None:
    store = InMemoryDynamoDBStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)

    # 1. Prohibited paths rejected
    for bad in [".env", ".github/workflows/ci.yml", "keys/id_rsa", "cert.pem", "../escape.py"]:
        with pytest.raises(NonRetryableJobError):
            create_execution_proposal(
                store,
                repo_id="42",
                actor="alice",
                data=ExecutionProposalCreate(
                    title="Bad path",
                    base_branch="main",
                    expected_base_sha=_BASE_SHA,
                    changes=[ProposedFileChange(path=bad, content="x")],
                ),
            )

    # 2. Modified proposal after approval transitions to stale
    p_mod = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    p_mod = approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p_mod["execId"],
        approver="bob",
        proposal_digest=p_mod["proposalDigest"],
    )
    p_mod["changes"][0]["content"] = "tampered()"
    store.put_item(p_mod)
    with pytest.raises(NonRetryableJobError, match="proposal_modified_after_approval"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p_mod["execId"],
            actor="bob",
            merge_executor_enabled=True,
        )
    assert get_execution_record(store, "42", p_mod["execId"])["status"] == "stale"  # type: ignore[index]

    # 3. Expired approval transitions to stale
    p_exp = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    p_exp = approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p_exp["execId"],
        approver="bob",
        proposal_digest=p_exp["proposalDigest"],
    )
    p_exp["approval"]["expiresAtEpoch"] = int(time.time()) - 10
    store.put_item(p_exp)
    with pytest.raises(NonRetryableJobError, match="approval_expired"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p_exp["execId"],
            actor="bob",
            merge_executor_enabled=True,
        )
    assert get_execution_record(store, "42", p_exp["execId"])["status"] == "stale"  # type: ignore[index]

    # 4. Stale base SHA detected before branch creation
    p_sha = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p_sha["execId"],
        approver="bob",
        proposal_digest=p_sha["proposalDigest"],
    )
    gh_moved = _FakeGitHubWriteClient(base_sha="f" * 40)
    with pytest.raises(NonRetryableJobError, match="stale_base_sha"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p_sha["execId"],
            actor="bob",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh_moved,
            permission_preflight=lambda _i: {"contents:write": True, "pull_requests:write": True},
        )
    assert get_execution_record(store, "42", p_sha["execId"])["status"] == "stale"  # type: ignore[index]

    # 5. Missing GitHub write permissions fail preflight with zero writes
    p_perm = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p_perm["execId"],
        approver="bob",
        proposal_digest=p_perm["proposalDigest"],
    )
    gh_clean = _FakeGitHubWriteClient()
    with pytest.raises(NonRetryableJobError, match="missing_github_permissions"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p_perm["execId"],
            actor="bob",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh_clean,
            permission_preflight=lambda _i: {"contents:write": False, "pull_requests:write": False},
        )
    assert gh_clean.commits == [] and gh_clean.prs == []

    # 6. Policy veto blocks execution
    store.put_item(
        {"PK": "REPO#42", "SK": "POLICY#CURRENT", "config": {"merge_policy": {"vetoed": True}}}
    )
    p_veto = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p_veto["execId"],
        approver="bob",
        proposal_digest=p_veto["proposalDigest"],
    )
    with pytest.raises(NonRetryableJobError, match="blocked_by_policy_veto"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p_veto["execId"],
            actor="bob",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: _FakeGitHubWriteClient(),
            permission_preflight=lambda _i: {"contents:write": True, "pull_requests:write": True},
        )

    # 7. Cancel & illegal state transition rejected
    p_can = create_execution_proposal(store, repo_id="42", actor="alice", data=_sample_proposal())
    cancelled = cancel_execution(store, repo_id="42", exec_id=p_can["execId"], actor="alice")
    assert cancelled["status"] == "cancelled"
    with pytest.raises(InvalidStateTransitionError):
        transition_execution_state(store, cancelled, "approved", actor="alice")


def test_feature_flag_defaults_false_in_config_templates() -> None:
    assert AppSettings(_env_file=None).merge_executor_enabled is False  # type: ignore[call-arg]
    assert "MERGE_EXECUTOR_ENABLED=false" in (_REPO_ROOT / ".env.example").read_text(
        encoding="utf-8"
    )
    assert 'key: MERGE_EXECUTOR_ENABLED\n        value: "false"' in (
        _REPO_ROOT / "render.yaml"
    ).read_text(encoding="utf-8")
