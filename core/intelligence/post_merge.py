"""Post-Merge Monitoring & Safe Recovery Proposals (F15).

Correlates post-merge CI failures with recent merged PRs (explicitly labeled as correlation,
never causal certainty). Proposes idempotent revert PRs that ALWAYS require human approval.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RevertProposal:
    repo_id: str
    pr_number: int
    merge_sha: str
    failure_sha: str
    dedup_key: str
    correlation_note: str
    requires_human_approval: bool
    auto_merge_allowed: bool
    title: str
    body: str


def correlate_post_merge_failure(
    *,
    repo_id: str,
    recent_merges: list[dict[str, Any]],
    failure_sha: str,
    ci_conclusion: str,
) -> RevertProposal | None:
    """Correlate a failing default-branch CI event with a recent merged PR."""
    if (ci_conclusion or "").strip().lower() not in {"failure", "failed", "timed_out"}:
        return None
    if not recent_merges:
        return None

    matched = next(
        (m for m in recent_merges if str(m.get("merge_sha") or "") == failure_sha),
        recent_merges[0],
    )
    pr_num = int(matched.get("pr_number") or 0)
    merge_sha = str(matched.get("merge_sha") or failure_sha)
    if pr_num <= 0 or not merge_sha:
        return None

    exact = merge_sha == failure_sha
    note = (
        f"Exact commit match: CI failed on merge SHA {merge_sha[:8]} for PR #{pr_num}."
        if exact
        else (
            f"Temporal correlation only (not causal certainty): CI failed on {failure_sha[:8]} "
            f"shortly after PR #{pr_num} ({merge_sha[:8]}) merged."
        )
    )
    return RevertProposal(
        repo_id=str(repo_id),
        pr_number=pr_num,
        merge_sha=merge_sha,
        failure_sha=failure_sha,
        dedup_key=f"revert#{repo_id}#{merge_sha}",
        correlation_note=note,
        requires_human_approval=True,
        auto_merge_allowed=False,
        title=f"Revert PR #{pr_num} ({merge_sha[:8]}) — CI regression investigation",
        body=(
            f"### Proposed recovery (human approval required)\n\n"
            f"- Original PR: `#{pr_num}`\n"
            f"- Merge commit: `{merge_sha}`\n"
            f"- Failing commit: `{failure_sha}`\n"
            f"- Evidence: {note}\n\n"
            "This proposal **will never auto-merge**. Verify root cause before applying."
        ),
    )
