"""Adversarial & readiness tests for ME-H1, ME-M1, and OS-level sandbox isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.intelligence.jobs import NonRetryableJobError
from core.intelligence.sandbox import (
    SandboxRunner,
    _build_bwrap_argv,
    _build_seatbelt_argv,
    probe_os_sandbox,
)
from core.merge_executor import (
    ExecutionProposalCreate,
    ProposedFileChange,
    approve_execution_proposal,
    cancel_execution,
    create_execution_proposal,
    execute_merge_proposal,
    get_execution_record,
)

_BASE_SHA = "a" * 40


class _TransientGH:
    def __init__(self, *, fail_pr_once: bool = False) -> None:
        self.fail_pr_once = fail_pr_once
        self.branches: dict[str, str] = {"main": _BASE_SHA}
        self.prs: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []

    def get_branch_sha(self, full_name: str, branch: str) -> str:
        from core.github_client import BranchNotFoundError

        del full_name
        if branch not in self.branches:
            raise BranchNotFoundError(f"missing_branch:{branch}")
        return self.branches[branch]

    def create_branch(self, full_name: str, branch_name: str, base_sha: str) -> dict[str, Any]:
        del full_name
        self.branches[branch_name] = base_sha
        return {"ref": f"refs/heads/{branch_name}"}

    def get_file_sha(self, full_name: str, path: str, ref: str) -> str | None:
        del full_name, path, ref
        return None

    def commit_file_change(self, full_name: str, **kwargs: Any) -> dict[str, Any]:
        del full_name
        self.commits.append(dict(kwargs))
        return {"commit": {"sha": "b" * 40}}

    def find_open_pr_by_head(self, full_name: str, head_ref: str) -> dict[str, Any] | None:
        del full_name
        b = head_ref.split(":", 1)[-1]
        return next((p for p in self.prs if p["head"] == b), None)

    def create_pull_request(
        self, full_name: str, *, title: str, body: str, head: str, base: str
    ) -> dict[str, Any]:
        del full_name, body, base
        if self.fail_pr_once:
            self.fail_pr_once = False
            raise RuntimeError("github_502_transient")
        pr = {"number": len(self.prs) + 1, "html_url": "https://example/pr/1", "head": head}
        self.prs.append(pr)
        return pr

    def close(self) -> None:
        pass


def _approved(store: InMemoryDynamoDBStore) -> dict[str, Any]:
    persist_installation_binding(store, repo_id="42", full_name="org/a", installation_id=7)
    p = create_execution_proposal(
        store,
        repo_id="42",
        actor="alice",
        data=ExecutionProposalCreate(
            title="Update doc",
            base_branch="main",
            expected_base_sha=_BASE_SHA,
            changes=[ProposedFileChange(path="a.py", content="x = 1\n")],
        ),
    )
    return approve_execution_proposal(
        store,
        repo_id="42",
        exec_id=p["execId"],
        approver="bob",
        proposal_digest=p["proposalDigest"],
    )


def test_me_h1_mandatory_permission_preflight_fails_closed() -> None:
    store = InMemoryDynamoDBStore()
    p1 = _approved(store)
    gh = _TransientGH()

    # None preflight MUST fail closed
    with pytest.raises(NonRetryableJobError, match="permission_preflight_required"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p1["execId"],
            actor="worker",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh,
            permission_preflight=None,
        )
    assert gh.commits == [] and gh.prs == []

    # Exception in preflight MUST fail closed
    p2 = _approved(store)
    with pytest.raises(NonRetryableJobError, match="permission_preflight_failed"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p2["execId"],
            actor="worker",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh,
            permission_preflight=lambda _i: (_ for _ in ()).throw(RuntimeError("api_down")),
        )
    assert gh.commits == [] and gh.prs == []


def test_me_m1_transient_error_stays_retryable_and_recovers_without_duplicates() -> None:
    store = InMemoryDynamoDBStore()
    p = _approved(store)
    gh = _TransientGH(fail_pr_once=True)
    ok_perms = lambda _i: {"contents:write": True, "pull_requests:write": True}  # noqa: E731

    # Attempt 1 hits transient 502 on PR creation — MUST NOT transition to terminal `failed`
    with pytest.raises(RuntimeError, match="github_502_transient"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p["execId"],
            actor="worker",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh,
            permission_preflight=ok_perms,
            is_final_attempt=False,
        )
    mid = get_execution_record(store, "42", p["execId"])
    assert mid is not None
    assert mid["status"] == "branch_created"
    assert mid["retryCount"] == 1

    # Attempt 2 succeeds cleanly reusing the already-created branch (no duplicate branch or PR)
    done = execute_merge_proposal(
        store=store,
        repo_id="42",
        exec_id=p["execId"],
        actor="worker",
        merge_executor_enabled=True,
        gh_write_factory=lambda _r, _i: gh,
        permission_preflight=ok_perms,
        is_final_attempt=False,
    )
    assert done["status"] == "completed"
    assert len(gh.prs) == 1
    assert len(gh.branches) == 2  # main + single exec branch


def test_me_m1_exhausted_retries_and_cancel_cannot_be_bypassed() -> None:
    store = InMemoryDynamoDBStore()
    p = _approved(store)
    gh = _TransientGH(fail_pr_once=True)
    ok_perms = lambda _i: {"contents:write": True, "pull_requests:write": True}  # noqa: E731

    with pytest.raises(RuntimeError, match="github_502_transient"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p["execId"],
            actor="worker",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh,
            permission_preflight=ok_perms,
            is_final_attempt=True,
        )
    rec = get_execution_record(store, "42", p["execId"])
    assert rec is not None and rec["status"] == "failed"
    assert "retries_exhausted" in str(rec.get("failureReason") or "")

    # Cancelled execution cannot be executed on retry
    p_can = _approved(store)
    cancel_execution(store, repo_id="42", exec_id=p_can["execId"], actor="alice")
    res = execute_merge_proposal(
        store=store,
        repo_id="42",
        exec_id=p_can["execId"],
        actor="worker",
        merge_executor_enabled=True,
        gh_write_factory=lambda _r, _i: _TransientGH(),
        permission_preflight=ok_perms,
    )
    assert res["status"] == "cancelled"


def test_sandbox_os_isolation_probe_and_fail_closed_when_unavailable(monkeypatch: Any) -> None:
    # Probe returns structured dict on current host (on Windows, honestly unavailable)
    probe = probe_os_sandbox()
    assert "available" in probe and "backend" in probe and "reason" in probe

    # Even when execution_enabled=True, missing OS sandbox MUST fail closed (no fallback!)
    monkeypatch.setattr(
        "core.intelligence.sandbox.probe_os_sandbox",
        lambda: {"available": False, "backend": "none", "reason": "no_os_sandbox"},
    )
    res = SandboxRunner().run(
        language="python",
        check_name="pytest",
        files={"test_a.py": "def test_ok():\n    assert True\n"},
        execution_enabled=True,
    )
    assert res.status == "error"
    assert res.isolation_backend == "none"
    assert "OS-level sandbox unavailable" in res.output_excerpt

    # Verify Bubblewrap & Seatbelt command builders enforce strict kernel isolation flags
    bwrap_argv = _build_bwrap_argv("/usr/bin/bwrap", Path("/tmp/ws"), ["python3", "-m", "pytest"])  # noqa: S108
    for flag in ("--unshare-all", "--clearenv", "--die-with-parent", "--new-session"):
        assert flag in bwrap_argv

    sb_argv = _build_seatbelt_argv(
        "/usr/bin/sandbox-exec",
        Path("/tmp/ws"),  # noqa: S108
        ["python3", "-m", "pytest"],
    )
    assert "(deny default)" in sb_argv[2]
    assert "(deny network*)" in sb_argv[2]


def test_me_m2_idempotent_commit_skips_matching_blob_sha() -> None:
    from core.merge_executor import _git_blob_sha

    store = InMemoryDynamoDBStore()
    p = _approved(store)
    content = str(p["changes"][0]["content"])
    desired_blob = _git_blob_sha(content)

    class _AlreadyCommittedGH(_TransientGH):
        def get_file_sha(self, full_name: str, path: str, ref: str) -> str | None:
            del full_name, path, ref
            return desired_blob

    gh = _AlreadyCommittedGH()
    done = execute_merge_proposal(
        store=store,
        repo_id="42",
        exec_id=p["execId"],
        actor="worker",
        merge_executor_enabled=True,
        gh_write_factory=lambda _r, _i: gh,
        permission_preflight=lambda _i: {"contents:write": True, "pull_requests:write": True},
    )
    assert done["status"] == "completed"
    # Zero redundant commits created because remote blob SHA already matched!
    assert gh.commits == []
    assert len(gh.prs) == 1


def test_me_l1_non_404_branch_error_propagates() -> None:
    store = InMemoryDynamoDBStore()
    p = _approved(store)

    class _ServerErrorBranchGH(_TransientGH):
        def get_branch_sha(self, full_name: str, branch: str) -> str:
            del full_name
            if branch == "main":
                return _BASE_SHA
            raise RuntimeError("github_500_server_error")

    gh = _ServerErrorBranchGH()
    with pytest.raises(RuntimeError, match="github_500_server_error"):
        execute_merge_proposal(
            store=store,
            repo_id="42",
            exec_id=p["execId"],
            actor="worker",
            merge_executor_enabled=True,
            gh_write_factory=lambda _r, _i: gh,
            permission_preflight=lambda _i: {"contents:write": True, "pull_requests:write": True},
        )
    # Branch was NOT blindly created after a 500 error!
    assert len(gh.branches) == 1


def test_sb_m2_sbpl_escaping_and_control_char_rejection() -> None:
    from core.intelligence.sandbox import _escape_sbpl_string, _safe_runtime_mounts

    assert _escape_sbpl_string('a\\b"c') == 'a\\\\b\\"c'
    assert _escape_sbpl_string("dir with spaces/café") == "dir with spaces/café"
    with pytest.raises(ValueError, match="Invalid control character"):
        _escape_sbpl_string("bad\npath")
    with pytest.raises(ValueError, match="Invalid control character"):
        _escape_sbpl_string("bad\x00path")

    # SB-M1: forbidden mount prefixes are never returned
    mounts = _safe_runtime_mounts(("/", "/home", "/root", "/etc", "../escape"))
    for bad in ("/", "/home", "/root", "/etc", "../escape"):
        assert bad not in mounts
