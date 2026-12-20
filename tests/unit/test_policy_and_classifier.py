"""Unit and security invariant tests for PR classifier, policy engine, and merge executor."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.config import load_config
from core.models import Classification, Evidence, FileChange, MergeJob, PRFacts, RepoState
from core.policy import decide_merge
from core.pr_state import PRLifecycleState, on_new_push, transition
from functions.merge_executor.handler import execute_merge
from plugins.classifiers.rule_based import RuleBasedClassifier


def _cfg(merge_enabled: bool = True):
    cfg = load_config("holiday-mode.example.yml")
    cfg.merge_policy.enabled = merge_enabled
    return cfg


def _facts(
    files: list[FileChange],
    *,
    trust_tier: str = "trusted",
    guard_verdict: str = "clean",
    head_sha: str = "sha-1",
) -> PRFacts:
    return PRFacts(
        number=5,
        base_sha="base-0",
        head_sha=head_sha,
        files=files,
        additions=sum(f.additions for f in files),
        deletions=sum(f.deletions for f in files),
        trust_tier=trust_tier,  # type: ignore[arg-type]
        guard_verdict=guard_verdict,  # type: ignore[arg-type]
    )


@pytest.mark.unit
def test_classifier_rules_order() -> None:
    cfg = _cfg()
    clf = RuleBasedClassifier()

    sec = clf.classify(_facts([FileChange(filename=".github/workflows/ci.yml", additions=2)]), cfg)
    assert sec.type == "security_sensitive"
    assert sec.risk_level == "high"

    traversal = clf.classify(_facts([FileChange(filename="../etc/passwd", additions=1)]), cfg)
    assert traversal.type == "security_sensitive"

    dep = clf.classify(_facts([FileChange(filename="pyproject.toml", additions=1)]), cfg)
    assert dep.type == "dependency"

    docs = clf.classify(_facts([FileChange(filename="docs/guide.md", additions=10)]), cfg)
    assert docs.type == "docs"
    assert docs.risk_level == "low"

    fix = clf.classify(
        _facts([FileChange(filename="core/ids.py", status="modified", additions=4)]), cfg
    )
    assert fix.type == "small_fix"

    feat = clf.classify(
        _facts([FileChange(filename="core/new_mod.py", status="added", additions=120)]), cfg
    )
    assert feat.type == "feature"


@pytest.mark.security
@pytest.mark.parametrize(
    ("trust_tier", "verdict", "filename", "expected_rule"),
    [
        ("new", "clean", "README.md", "hard_floor.trust"),
        ("trusted", "suspicious", "README.md", "hard_floor.verdict"),
        ("trusted", "blocked", "README.md", "hard_floor.verdict"),
        ("trusted", "clean", ".github/workflows/ci.yml", "hard_floor.paths"),
        ("trusted", "clean", "src/auth/login.py", "hard_floor.paths"),
        ("trusted", "clean", "package.json", "hard_floor.paths"),
    ],
)
def test_policy_hard_floor_invariants(
    trust_tier: str, verdict: str, filename: str, expected_rule: str
) -> None:
    cfg = _cfg(merge_enabled=True)
    facts = _facts(
        [FileChange(filename=filename, additions=2)], trust_tier=trust_tier, guard_verdict=verdict
    )
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    ev = [Evidence(kind="ci", status="pass", head_sha="sha-1")]
    state = RepoState(session_active=True)

    dec = decide_merge(facts, cls, ev, cfg, state)
    assert dec.allowed is False
    assert dec.rule == expected_rule


@pytest.mark.security
def test_policy_rejects_stale_sha_evidence() -> None:
    cfg = _cfg(merge_enabled=True)
    facts = _facts([FileChange(filename="README.md", additions=2)], head_sha="new-sha")
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    ev = [Evidence(kind="ci", status="pass", head_sha="old-sha")]
    dec = decide_merge(facts, cls, ev, cfg, RepoState(session_active=True))
    assert dec.allowed is False
    assert dec.rule == "evidence_missing"


@pytest.mark.security
def test_policy_denies_when_master_switch_off_or_breaker_or_incident() -> None:
    facts = _facts([FileChange(filename="README.md", additions=2)])
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    ev = [Evidence(kind="ci", status="pass", head_sha="sha-1")]

    assert (
        decide_merge(facts, cls, ev, _cfg(merge_enabled=False), RepoState(session_active=True)).rule
        == "master_switch"
    )
    assert (
        decide_merge(
            facts,
            cls,
            ev,
            _cfg(merge_enabled=True),
            RepoState(session_active=True, breaker_tripped=True),
        ).rule
        == "circuit_breaker"
    )
    assert (
        decide_merge(
            facts,
            cls,
            ev,
            _cfg(merge_enabled=True),
            RepoState(session_active=True, incident_level=1),
        ).rule
        == "incident"
    )


@pytest.mark.security
def test_policy_monotonicity_adding_protected_path_never_allows() -> None:
    cfg = _cfg(merge_enabled=True)
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    ev = [Evidence(kind="ci", status="pass", head_sha="sha-1")]
    state = RepoState(session_active=True)

    base = _facts([FileChange(filename="README.md", additions=2)])
    assert decide_merge(base, cls, ev, cfg, state).allowed is True

    with_protected = _facts(
        [
            FileChange(filename="README.md", additions=2),
            FileChange(filename=".github/workflows/deploy.yml", additions=1),
        ]
    )
    assert decide_merge(with_protected, cls, ev, cfg, state).allowed is False


@pytest.mark.unit
def test_merge_executor_requires_explicit_approval_in_v1() -> None:
    cfg = _cfg(merge_enabled=True)
    facts = _facts([FileChange(filename="README.md", additions=2)])
    cls = Classification(type="docs", size_tier="xs", risk_level="low")
    job = MergeJob(
        job_id="j1",
        repo_id="1",
        pr_number=5,
        verified_sha="sha-1",
        veto_until=datetime.now(UTC),
    )
    from core.ddb import InMemoryDynamoDBStore

    res = execute_merge(
        repo_full_name="org/repo",
        job=job,
        facts=facts,
        cls=cls,
        evidence=[Evidence(kind="ci", status="pass", head_sha="sha-1")],
        cfg=cfg,
        state=RepoState(session_active=True),
        gh_write=None,
        require_explicit_approval=True,
        store=InMemoryDynamoDBStore(),
    )
    assert res.merged is False
    assert res.decision.rule == "explicit_approval_required"


@pytest.mark.unit
def test_pr_state_push_resets_to_received() -> None:
    s = transition(PRLifecycleState.RECEIVED, PRLifecycleState.SCREENED)
    s = transition(s, PRLifecycleState.CLASSIFIED)
    s = transition(s, PRLifecycleState.SUMMARISED)
    s = transition(s, PRLifecycleState.VERIFYING)
    assert on_new_push(s) == PRLifecycleState.RECEIVED
