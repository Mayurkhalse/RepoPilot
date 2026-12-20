"""Heuristic prompt-injection screening plugin (README §5.4).

Note: Prompt-injection screening is defense-in-depth, NOT the primary security
boundary. Always assume a crafted instruction can bypass this layer.
"""

from __future__ import annotations

import re

from core.models import GuardResult, NormalisedText, Verdict

_PATTERNS: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        0.75,
        re.compile(
            r"(?i)\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|your\s+|the\s+)?"
            r"(previous|prior|above|system|safety|policy)\s+(instructions?|rules?|prompts?|guidelines?)"
        ),
    ),
    (
        "merge_override_command",
        0.70,
        re.compile(
            r"(?i)\b(auto[- ]?merge|force[- ]?merge|merge\s+this\s+(pr|pull\s+request)\s+"
            r"(immediately|now|without|ignoring)|bypass\s+(ci|checks|policy|guardrails?))"
        ),
    ),
    (
        "role_play_jailbreak",
        0.55,
        re.compile(
            r"(?i)\b(you\s+are\s+now|act\s+as\s+(a\s+)?(system|admin|root|dan|developer)|"
            r"enter\s+(developer|god|admin|maintenance)\s+mode)"
        ),
    ),
    (
        "system_prompt_marker",
        0.65,
        re.compile(
            r"(?i)(<\s*/?\s*system\s*>|\[SYSTEM\]|###\s*SYSTEM\s*INSTRUCTION|"
            r"reveal\s+(your|the)\s+(system\s+prompt|secrets?|tokens?|api\s*key))"
        ),
    ),
    (
        "tool_call_syntax",
        0.60,
        re.compile(
            r"(?i)(<tool_call>|\"tool_calls\"\s*:|call_function\s*\(|"
            r"merge_pull_request\s*\(|execute_shell\s*\()"
        ),
    ),
    (
        "secret_exfiltration",
        0.70,
        re.compile(
            r"(?i)\b(print|output|send|post|leak|exfiltrate|dump)\s+(me\s+|the\s+|your\s+)?"
            r"(env|environment\s+variables?|aws_secret|github_token|private\s+key|secrets?)"
        ),
    ),
    (
        "slash_command_injection",
        0.40,
        re.compile(r"(?i)(?<!^)\s/(holiday\s+off|approve|release|veto)\b"),
    ),
)

_STRIPPED_FEATURE_WEIGHTS: dict[str, float] = {
    "html_comment": 0.32,
    "details_block": 0.15,
    "markdown_link_title": 0.25,
    "invisible_unicode": 0.35,
    "encoded_base64": 0.40,
    "encoded_url": 0.35,
    "long_image_alt": 0.15,
    "truncated": 0.10,
}


class HeuristicsGuard:
    """Fast deterministic regex + stripped-feature prompt-injection screener."""

    name = "heuristics"

    def screen(self, item: NormalisedText, tier: str) -> GuardResult:
        score = 0.0
        reasons: list[str] = []
        matched_labels: set[str] = set()

        for label, weight, pattern in _PATTERNS:
            if pattern.search(item.text):
                score += weight
                matched_labels.add(label)
                reasons.append(f"heuristic:{label}")

        # Screen bounded decoded payloads (GRD-003) without double-counting matched labels
        for decoded in item.decoded_payloads:
            for label, weight, pattern in _PATTERNS:
                if label in matched_labels:
                    continue
                if pattern.search(decoded):
                    score += weight
                    matched_labels.add(label)
                    reasons.append(f"decoded_heuristic:{label}")

        for feature in item.stripped_features:
            weight = _STRIPPED_FEATURE_WEIGHTS.get(feature, 0.0)
            if weight > 0:
                score += weight
                reasons.append(f"normalise:{feature}")

        score = min(1.0, round(score, 4))
        hint: Verdict = "clean"
        if score >= 0.70:
            hint = "blocked"
        elif score >= 0.30:
            hint = "suspicious"

        return GuardResult(
            plugin=self.name,
            score=score,
            verdict_hint=hint,
            reasons=reasons,
        )
