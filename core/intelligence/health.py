"""Repository Health Indicators (F19) & Non-Ranking Contributor Context (F20).

Every health indicator exposes its exact formula and raw counts (no invented magic scores).
Contributor summaries provide objective collaboration context only — never employee rankings.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any


def compute_health_metrics(
    *,
    file_paths: list[str],
    doc_coverage_ratio: float | None,
    ci_pass_count: int,
    ci_total_count: int,
    quarantined_count: int,
    dead_jobs_count: int,
    cycle_count: int,
) -> dict[str, Any]:
    """Compute explainable, formula-backed repository health metrics."""
    code_files = [
        p
        for p in file_paths
        if p.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java"))
    ]
    test_files = [
        p for p in code_files if "test" in p.lower() or p.endswith(("_test.go", ".spec.ts"))
    ]
    non_test_code = max(0, len(code_files) - len(test_files))
    test_ratio = round(len(test_files) / non_test_code, 3) if non_test_code > 0 else None
    ci_rate = round(ci_pass_count / ci_total_count, 3) if ci_total_count > 0 else None

    warnings: list[str] = []
    if cycle_count > 0:
        warnings.append(f"{cycle_count} circular import cycle(s) detected")
    if dead_jobs_count > 0:
        warnings.append(f"{dead_jobs_count} dead-letter job(s) require attention")
    if quarantined_count > 0:
        warnings.append(f"{quarantined_count} item(s) currently quarantined")
    if ci_rate is not None and ci_rate < 0.8:
        warnings.append(f"CI pass rate is {ci_rate:.1%} ({ci_pass_count}/{ci_total_count})")

    return {
        "metrics": {
            "codeFilesCount": non_test_code,
            "testFilesCount": len(test_files),
            "testToCodeFileRatio": test_ratio,
            "documentationCoverageRatio": doc_coverage_ratio,
            "ciPassRate": ci_rate,
            "ciPassCount": ci_pass_count,
            "ciTotalCount": ci_total_count,
            "quarantinedCount": quarantined_count,
            "deadJobsCount": dead_jobs_count,
            "circularDependenciesCount": cycle_count,
        },
        "formulas": {
            "testToCodeFileRatio": "testFilesCount / codeFilesCount",
            "documentationCoverageRatio": "documentedSymbols / totalPublicSymbols",
            "ciPassRate": "ciPassCount / ciTotalCount",
        },
        "warnings": warnings,
        "summary": (
            f"{len(warnings)} attention item(s)"
            if warnings
            else "No active health warnings detected from available evidence."
        ),
    }


def summarize_contributors(
    *,
    prs: list[dict[str, Any]],
    issues: list[dict[str, Any]],
) -> dict[str, Any]:
    """Provide neutral, non-ranking collaboration context grounded in repo items."""
    by_user: dict[str, dict[str, int]] = defaultdict(
        lambda: {"prsAuthored": 0, "approvalsRecorded": 0, "issuesAuthored": 0}
    )
    for pr in prs:
        author = str(pr.get("author") or "").strip()
        if author and author != "unknown":
            by_user[author]["prsAuthored"] += 1
        for ap in pr.get("approvals") or []:
            u = str(ap.get("user") or "").strip()
            if u:
                by_user[u]["approvalsRecorded"] += 1
    for iss in issues:
        author = str(iss.get("author") or "").strip()
        if author and author != "unknown":
            by_user[author]["issuesAuthored"] += 1

    collaborators = [
        {"login": login, **counts}
        for login, counts in sorted(by_user.items(), key=lambda kv: kv[0].lower())
    ]
    return {
        "note": (
            "Objective collaboration context sorted alphabetically. "
            "Do not use counts as individual performance rankings."
        ),
        "collaborators": collaborators,
    }
