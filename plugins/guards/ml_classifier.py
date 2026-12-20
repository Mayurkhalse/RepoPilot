"""Optional CPU ML prompt-injection classifier adapter (README §5.4).

Evaluated candidate model (TD-004):
  `protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0, ~185 MB ONNX / ~738 MB fp32).
This adapter never fabricates scores. If `required=True` and no model/predictor is
configured, it fails closed with `verdict_hint='suspicious'`.
"""

from __future__ import annotations

import math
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
        chunk_overlap: int | None = None,
    ) -> None:
        if chunk_chars <= 0:
            raise ValueError("chunk_chars must be positive")
        resolved_overlap = (
            (200 if chunk_chars > 200 else 0) if chunk_overlap is None else chunk_overlap
        )
        if resolved_overlap < 0 or resolved_overlap >= chunk_chars:
            raise ValueError("chunk_overlap must be >= 0 and < chunk_chars")
        self._predictor = predictor
        self._required = required
        self._chunk_chars = chunk_chars
        self._chunk_overlap = resolved_overlap

    def _build_chunks(self, text: str) -> list[str]:
        if len(text) <= self._chunk_chars:
            return [text]
        step = self._chunk_chars - self._chunk_overlap
        chunks: list[str] = []
        pos = 0
        while pos < len(text):
            chunks.append(text[pos : pos + self._chunk_chars])
            if pos + self._chunk_chars >= len(text):
                break
            pos += step
        return chunks

    def _validate_score(self, raw_output: object) -> float | None:
        if isinstance(raw_output, bool) or not isinstance(raw_output, (int, float)):
            return None
        val = float(raw_output)
        if not math.isfinite(val) or val < 0.0 or val > 1.0:
            return None
        return val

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

        max_score = 0.0
        for chunk in self._build_chunks(text):
            validated = self._validate_score(self._predictor(chunk))
            if validated is None:
                return GuardResult(
                    plugin=self.name,
                    score=0.50,
                    verdict_hint="suspicious",
                    reasons=["ml_classifier:invalid_output:fail_closed"],
                )
            max_score = max(max_score, validated)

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
