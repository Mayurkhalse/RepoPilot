"""Layered input guardrail runner with trust-tier thresholds (README §5.4)."""

from __future__ import annotations

from collections.abc import Sequence

from core.config import Config
from core.models import CombinedGuardVerdict, GuardResult, NormalisedText, TrustTier, Verdict
from core.plugin_api import InputGuard


def _tier_thresholds(cfg: Config, tier: TrustTier) -> tuple[float, float]:
    th = cfg.guardrails.input.thresholds
    if tier == "trusted":
        return th.trusted.suspicious, th.trusted.blocked
    if tier == "known":
        return th.known.suspicious, th.known.blocked
    return th.new.suspicious, th.new.blocked


def run_input_guardrails(
    fields: dict[str, NormalisedText],
    *,
    tier: TrustTier,
    guards: Sequence[InputGuard],
    config: Config,
) -> CombinedGuardVerdict:
    """Screen all normalised fields across all configured guards.

    Fails closed: if any guard raises an exception, that field is scored as
    suspicious/blocked rather than silently passing.
    """
    suspicious_th, blocked_th = _tier_thresholds(config, tier)
    layer_results: list[GuardResult] = []
    reasons: list[str] = []
    max_score = 0.0
    force_blocked = False
    force_suspicious = False

    for field_name, norm_item in fields.items():
        for guard in guards:
            try:
                res = guard.screen(norm_item, tier)
            except Exception as exc:  # noqa: BLE001 - fail closed
                res = GuardResult(
                    plugin=getattr(guard, "name", "unknown"),
                    score=max(0.75, suspicious_th),
                    verdict_hint="suspicious",
                    reasons=[f"guard_exception:{type(exc).__name__}"],
                )
                force_suspicious = True
            layer_results.append(res)
            max_score = max(max_score, res.score)
            if any(
                r in {"bedrock_guardrail:intervened", "ml_classifier:high_confidence_injection"}
                for r in res.reasons
            ):
                force_blocked = True
            elif any(
                r.startswith("guard_exception:") or r.endswith(":fail_closed")
                for r in res.reasons
            ):
                force_suspicious = True
            for r in res.reasons:
                tag = f"{field_name}:{r}"
                if tag not in reasons:
                    reasons.append(tag)

    verdict: Verdict = "clean"
    if force_blocked or max_score >= blocked_th:
        verdict = "blocked"
    elif force_suspicious or max_score >= suspicious_th:
        verdict = "suspicious"

    return CombinedGuardVerdict(
        verdict=verdict,
        score=round(max_score, 4),
        trust_tier=tier,
        layer_results=layer_results,
        fields_screened=sorted(fields.keys()),
        reasons=reasons,
    )
