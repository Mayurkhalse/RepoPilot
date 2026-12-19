"""Deterministic merge policy engine (README §10).

Pure function operating strictly on structured facts — never reads raw PR text.
"""

from __future__ import annotations

from core.config import Config
from core.models import Classification, Decision, Evidence, PRFacts, RepoState
from plugins.classifiers.rule_based import match_any_paths


def _allow(rule: str, reason: str) -> Decision:
    return Decision(allowed=True, rule=rule, reason=reason)


def _deny(rule: str, reason: str) -> Decision:
    return Decision(allowed=False, rule=rule, reason=reason)


def latest_evidence(evidence: list[Evidence], kind: str, *, head_sha: str) -> Evidence | None:
    """Return the most recent evidence entry matching kind AND exact head_sha."""
    matches = [ev for ev in evidence if ev.kind == kind and ev.head_sha == head_sha]
    if not matches:
        return None
    matches.sort(key=lambda ev: ev.recorded_at, reverse=True)
    return matches[0]


def decide_merge(
    facts: PRFacts,
    cls: Classification,
    evidence: list[Evidence],
    cfg: Config,
    state: RepoState,
) -> Decision:
    """Compute merge eligibility purely from structured facts and policy config."""
    # 1. Master switches
    if not cfg.merge_policy.enabled:
        return _deny("master_switch", "merge_policy.enabled is false")
    if state.breaker_tripped:
        return _deny("circuit_breaker", "auto-merge disabled after a revert")
    if state.incident_level > 0:
        return _deny("incident", f"operating level {state.incident_level}")

    # 2. Hard floor (cannot be relaxed without explicit override flag)
    floor = cfg.hard_floor
    if facts.guard_verdict in floor.never_merge_verdicts:
        return _deny("hard_floor.verdict", f"guard verdict {facts.guard_verdict}")
    if facts.trust_tier in floor.never_merge_trust_tiers:
        return _deny("hard_floor.trust", f"trust tier {facts.trust_tier}")
    hits = match_any_paths(facts.files, floor.never_merge_paths)
    if hits:
        return _deny("hard_floor.paths", f"protected paths: {hits}")
    if not facts.head_sha:
        return _deny("hard_floor.sha", "missing head_sha")

    # 3. Type rule
    rule = cfg.merge_policy.types.get(cls.type)
    if rule is None or not rule.allow:
        return _deny("type_not_allowed", f"{cls.type} not mergeable")

    # 4. Required evidence, strictly bound to current head SHA
    required = list(rule.requires)
    if floor.require_ci_pass and "ci" not in required:
        required.append("ci")

    for kind in required:
        ev = latest_evidence(evidence, kind, head_sha=facts.head_sha)
        if ev is None or ev.status != "pass":
            status = ev.status if ev is not None else "absent"
            return _deny("evidence_missing", f"{kind}: {status}")

    # 5. Rate limit
    if state.merges_this_hour >= cfg.limits.merges_per_hour:
        return _deny("rate_limit", "hourly merge cap reached")

    return _allow("eligible", f"{cls.type} with evidence {required}")
