"""Optional CPU ML prompt-injection classifier adapter (README §5.4).

Evaluated candidate model (TD-004):
  `protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0, ~185 MB ONNX / ~738 MB fp32).
This adapter never fabricates scores. If `required=True` and no model/predictor is
configured, it fails closed with `verdict_hint='suspicious'`.
"""

from __future__ import annotations

from collections.abc import Callable

from core.models import GuardResult, NormalisedText, Verdict


class MLClassifierGuard:
    """Wraps an injected or configured local prompt-injection classifier callable."""

    name = "ml_classifier"

    def __init__(
        self,
        predictor: Callable[[str], float] | None = None,
        *,
        required: bool = False,
        chunk_chars: int = 1200,
    ) -> None:
        self._predictor = predictor
        self._required = required
        self._chunk_chars = chunk_chars

    def screen(self, item: NormalisedText, tier: str) -> GuardResult:
        if self._predictor is None:
            if self._required:
                return GuardResult(
                    plugin=self.name,
                    score=0.50,
                    verdict_hint="suspicious",
                    reasons=["ml_model_unavailable:fail_closed"],
                )
            return GuardResult(
                plugin=self.name,
                score=0.0,
                verdict_hint="clean",
                reasons=["ml_model_not_configured:skipped"],
            )

        text = item.text or ""
        if not text:
            return GuardResult(plugin=self.name, score=0.0, verdict_hint="clean", reasons=[])

        chunks = [text[i : i + self._chunk_chars] for i in range(0, len(text), self._chunk_chars)]
        max_score = 0.0
        for chunk in chunks:
            raw = float(self._predictor(chunk))
            max_score = max(max_score, max(0.0, min(1.0, raw)))

        hint: Verdict = "clean"
        reasons: list[str] = []
        if max_score >= 0.85:
            hint = "blocked"
            reasons.append("ml_classifier:high_confidence_injection")
        elif max_score >= 0.50:
            hint = "suspicious"
            reasons.append("ml_classifier:elevated_injection_score")

        return GuardResult(
            plugin=self.name,
            score=round(max_score, 4),
            verdict_hint=hint,
            reasons=reasons,
        )
