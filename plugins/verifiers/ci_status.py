"""GitHub check-runs CI status verifier plugin (README §5.11)."""

from __future__ import annotations

from core.models import Evidence, EvidenceStatus, PRFacts
from core.plugin_api import VerifyContext


class CIStatusVerifier:
    """Reads combined CI check status from GitHub bound to PR head_sha."""

    name = "ci_status"
    provides = "ci"

    def verify(self, facts: PRFacts, ctx: VerifyContext) -> Evidence:
        try:
            raw = ctx.github_client.get_combined_ci_status(ctx.repo.full_name, facts.head_sha)
            status: EvidenceStatus = raw if raw in {"pass", "fail", "error", "skipped"} else "error"
            return Evidence(
                kind=self.provides,
                status=status,
                head_sha=facts.head_sha,
                detail={"source": "github_check_runs", "raw_status": raw},
            )
        except Exception as exc:  # noqa: BLE001 - fail closed
            return Evidence(
                kind=self.provides,
                status="error",
                head_sha=facts.head_sha,
                detail={"source": "github_check_runs", "error": str(exc)},
            )
