"""Security tests for cross-PR/repo ACK isolation and merge-time approver permission checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core.config import Config, HolidayModeConfig, MergePolicyConfig
from core.ddb import InMemoryDynamoDBStore, ack_key
from core.models import Classification, Evidence, FileChange, MergeJob, PRFacts, RepoState
from functions.merge_executor.handler import execute_merge

_SHA = "a" * 40


def _cfg() -> Config:
    return Config(
        holiday_mode=HolidayModeConfig(back_on="TBD"),
        merge_policy=MergePolicyConfig(enabled=True),
    )


def _facts(number: int, head_sha: str = _SHA) -> PRFacts:
    return PRFacts(
        number=number,
        base_sha="b" * 40,
        head_sha=head_sha,
        files=[FileChange(filename="README.md", additions=2, deletions=0)],
        additions=2,
        deletions=0,
        trust_tier="trusted",
        guard_verdict="clean",
    )


def _cls() -> Classification:
    return Classification(type="docs", size_tier="xs", risk_level="low")


def _evidence(head_sha: str = _SHA) -> list[Evidence]:
    return [Evidence(kind="ci", status="pass", source="github", head_sha=head_sha)]


def _job(repo_id: str, pr_number: int, job_id: str = "j1", sha: str = _SHA) -> MergeJob:
    return MergeJob(
        job_id=job_id,
        repo_id=repo_id,
        pr_number=pr_number,
        verified_sha=sha,
        status="awaiting_veto",
        veto_until=datetime.now(tz=UTC) + timedelta(minutes=30),
    )


class _FakeWriteGH:
    def __init__(self) -> None:
        self.merges: list[tuple[str, int, str]] = []

    def merge_pull_request(
        self, repo_full_name: str, number: int, *, expected_sha: str, method: str = "squash"
    ) -> dict[str, Any]:
        self.merges.append((repo_full_name, number, expected_sha))
        return {"merged": True, "sha": "m" * 40}


class _FakeReadPermGH:
    def __init__(self, perms: dict[str, Any] | Exception) -> None:
        self._perms = perms

    def get_user_permission(self, repo_full_name: str, username: str) -> Any:
        if isinstance(self._perms, Exception):
            raise self._perms
        return self._perms.get(username)


@pytest.mark.security
def test_cross_pr_and_cross_repo_ack_isolation() -> None:
    store = InMemoryDynamoDBStore()
    ak_pk, ak_sk = ack_key("42", 1, "maintainer")
    store.put_item({"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": _SHA})

    gh_w = _FakeWriteGH()
    state = RepoState(session_active=True, incident_level=0)

    # PR #2 in same repo has no ACK -> rejected
    res_pr2 = execute_merge(
        repo_full_name="org/repo",
        job=_job("42", 2, job_id="j-pr2"),
        facts=_facts(2),
        cls=_cls(),
        evidence=_evidence(),
        cfg=_cfg(),
        state=state,
        gh_write=gh_w,  # type: ignore[arg-type]
        gh_read=_FakeReadPermGH({"maintainer": "admin"}),  # type: ignore[arg-type]
        store=store,
    )
    assert res_pr2.merged is False
    assert res_pr2.decision.rule == "explicit_approval_required"
    assert gh_w.merges == []

    # PR #1 in DIFFERENT repo (99) has no ACK -> rejected
    res_repo99 = execute_merge(
        repo_full_name="other/repo",
        job=_job("99", 1, job_id="j-repo99"),
        facts=_facts(1),
        cls=_cls(),
        evidence=_evidence(),
        cfg=_cfg(),
        state=state,
        gh_write=gh_w,  # type: ignore[arg-type]
        gh_read=_FakeReadPermGH({"maintainer": "admin"}),  # type: ignore[arg-type]
        store=store,
    )
    assert res_repo99.merged is False
    assert res_repo99.decision.rule == "explicit_approval_required"
    assert gh_w.merges == []

    # Positive control: PR #1 in repo 42 succeeds
    res_pr1 = execute_merge(
        repo_full_name="org/repo",
        job=_job("42", 1, job_id="j-pr1"),
        facts=_facts(1),
        cls=_cls(),
        evidence=_evidence(),
        cfg=_cfg(),
        state=state,
        gh_write=gh_w,  # type: ignore[arg-type]
        gh_read=_FakeReadPermGH({"maintainer": "admin"}),  # type: ignore[arg-type]
        store=store,
    )
    assert res_pr1.merged is True
    assert gh_w.merges == [("org/repo", 1, _SHA)]


@pytest.mark.security
@pytest.mark.parametrize(
    ("perms", "expected_rule"),
    [
        ({"maintainer": "read"}, "approver_permission_revoked"),
        ({"maintainer": "triage"}, "approver_permission_revoked"),
        ({"maintainer": "none"}, "approver_permission_revoked"),
        ({"maintainer": ""}, "approver_permission_check_failed"),
        ({"maintainer": None}, "approver_permission_check_failed"),
        (RuntimeError("github down"), "approver_permission_check_failed"),
    ],
)
def test_merge_time_approver_permission_fails_closed_without_minting_write_token(
    perms: dict[str, Any] | Exception,
    expected_rule: str,
) -> None:
    store = InMemoryDynamoDBStore()
    ak_pk, ak_sk = ack_key("42", 1, "maintainer")
    store.put_item({"PK": ak_pk, "SK": ak_sk, "user": "maintainer", "head_sha": _SHA})

    write_token_minted = {"count": 0}

    def _factory() -> Any:
        write_token_minted["count"] += 1
        return _FakeWriteGH()

    res = execute_merge(
        repo_full_name="org/repo",
        job=_job("42", 1),
        facts=_facts(1),
        cls=_cls(),
        evidence=_evidence(),
        cfg=_cfg(),
        state=RepoState(session_active=True, incident_level=0),
        gh_write=None,
        gh_write_factory=_factory,
        gh_read=_FakeReadPermGH(perms),  # type: ignore[arg-type]
        store=store,
    )
    assert res.merged is False
    assert res.decision.rule == expected_rule
    assert write_token_minted["count"] == 0


@pytest.mark.security
def test_multi_maintainer_ack_allows_if_at_least_one_approver_retains_write() -> None:
    store = InMemoryDynamoDBStore()
    for user in ("revoked-user", "active-maintainer"):
        ak_pk, ak_sk = ack_key("42", 1, user)
        store.put_item({"PK": ak_pk, "SK": ak_sk, "user": user, "head_sha": _SHA})

    gh_w = _FakeWriteGH()
    res = execute_merge(
        repo_full_name="org/repo",
        job=_job("42", 1),
        facts=_facts(1),
        cls=_cls(),
        evidence=_evidence(),
        cfg=_cfg(),
        state=RepoState(session_active=True, incident_level=0),
        gh_write=gh_w,  # type: ignore[arg-type]
        gh_read=_FakeReadPermGH({"revoked-user": "read", "active-maintainer": "write"}),  # type: ignore[arg-type]
        store=store,
    )
    assert res.merged is True
    assert gh_w.merges == [("org/repo", 1, _SHA)]
