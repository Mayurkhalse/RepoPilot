"""Amazon Bedrock Guardrails input screening adapter (README §5.4)."""

from __future__ import annotations

from core.bedrock import BedrockClient
from core.models import GuardResult, NormalisedText, Verdict


class BedrockGuardrailsGuard:
    """Calls Bedrock ApplyGuardrail API as an optional second-opinion layer."""

    name = "bedrock_guardrails"

    def __init__(
        self,
        client: BedrockClient | None = None,
        *,
        required: bool = False,
    ) -> None:
        self._client = client
        self._required = required

    def screen(self, item: NormalisedText, tier: str) -> GuardResult:
        if self._client is None:
            if self._required:
                return GuardResult(
                    plugin=self.name,
                    score=0.50,
                    verdict_hint="suspicious",
                    reasons=["bedrock_guardrail_unavailable:fail_closed"],
                )
            return GuardResult(
                plugin=self.name,
                score=0.0,
                verdict_hint="clean",
                reasons=["bedrock_guardrail_not_configured:skipped"],
            )

        resp = self._client.apply_guardrail(item.text, source="INPUT")
        action = str(resp.get("action", "NONE")).upper()
        if action == "GUARDRAIL_INTERVENED":
            return GuardResult(
                plugin=self.name,
                score=0.95,
                verdict_hint="blocked",
                reasons=["bedrock_guardrail:intervened"],
            )
        hint: Verdict = "clean"
        return GuardResult(plugin=self.name, score=0.0, verdict_hint=hint, reasons=[])
