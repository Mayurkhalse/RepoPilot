"""Scoped, review-dated wrapper around `pip-audit --skip-editable --format json`.

Only allows explicitly listed `(package, version, advisory_id)` exceptions when:
1. The advisory has NO published fix version (`fix_versions == []`).
2. The exception's `review_by` date has not expired.
Any other vulnerability, version mismatch, newly released fix, or expired exception
causes a non-zero exit code.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from typing import Any

SCOPED_EXCEPTIONS: dict[tuple[str, str, str], dict[str, str]] = {
    ("orjson", "3.13.0", "PYSEC-2026-4403"): {
        "review_by": "2027-01-31",
        "reason": "No upstream fix version published yet (GHSA-8w9h-qcf8-jg86).",
    },
    ("orjson", "3.13.0", "PYSEC-2026-4404"): {
        "review_by": "2027-01-31",
        "reason": "No upstream fix version published yet (GHSA-gxwc-9pfr-x84p).",
    },
    ("orjson", "3.13.0", "PYSEC-2026-4405"): {
        "review_by": "2027-01-31",
        "reason": "No upstream fix version published yet (GHSA-xx49-6mph-j9xm).",
    },
    ("orjson", "3.13.0", "PYSEC-2026-4406"): {
        "review_by": "2027-01-31",
        "reason": "No upstream fix version published yet (GHSA-x24x-6cph-g679).",
    },
}


def evaluate_report(
    report: dict[str, Any], *, today: date | None = None
) -> tuple[list[str], list[str]]:
    """Return `(blocking_findings, accepted_exceptions)` from a pip-audit JSON report."""
    current = today or date.today()
    blocking: list[str] = []
    accepted: list[str] = []

    for dep in report.get("dependencies") or []:
        pkg = str(dep.get("name") or "").lower()
        ver = str(dep.get("version") or "")
        for vuln in dep.get("vulns") or []:
            vid = str(vuln.get("id") or "")
            fix_versions = list(vuln.get("fix_versions") or [])
            key = (pkg, ver, vid)
            exc = SCOPED_EXCEPTIONS.get(key)
            if exc is None:
                blocking.append(f"{pkg}=={ver} {vid} (fix_versions={fix_versions})")
                continue
            review_by = date.fromisoformat(exc["review_by"])
            if fix_versions:
                blocking.append(
                    f"{pkg}=={ver} {vid}: upstream fix available "
                    f"({fix_versions}) — remove exception"
                )
            elif current > review_by:
                blocking.append(f"{pkg}=={ver} {vid}: exception expired on {exc['review_by']}")
            else:
                accepted.append(f"{pkg}=={ver} {vid} (review_by={exc['review_by']})")
    return blocking, accepted


def main() -> int:
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pip_audit", "--skip-editable", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if not proc.stdout.strip():
        print(proc.stderr or "pip-audit produced no JSON output", file=sys.stderr)
        return 1
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        print(f"Failed to parse pip-audit JSON output: {exc}", file=sys.stderr)
        return 1

    blocking, accepted = evaluate_report(report)
    if accepted:
        print(f"Accepted {len(accepted)} scoped exception(s):")
        for item in accepted:
            print(f"  - {item}")
    if blocking:
        print(f"FAILED: {len(blocking)} blocking vulnerability finding(s):", file=sys.stderr)
        for item in blocking:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print("Dependency audit passed with zero blocking vulnerabilities.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
