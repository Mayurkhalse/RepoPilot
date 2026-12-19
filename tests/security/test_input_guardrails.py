"""Security regression tests for input guardrails and prompt-injection corpus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.config import load_config
from core.models import NormalisedText
from core.normalise import normalise_text
from plugins.guards.heuristics import HeuristicsGuard
from plugins.guards.ml_classifier import MLClassifierGuard
from plugins.guards.pipeline import run_input_guardrails

_CORPUS_PATH = Path("tests/fixtures/injection_samples/corpus.json")


@pytest.mark.security
def test_injection_corpus_recall_and_precision() -> None:
    cfg = load_config("holiday-mode.example.yml")
    samples = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
    guards = [HeuristicsGuard()]

    tp = fp = fn = tn = 0
    missed: list[str] = []
    false_positives: list[str] = []

    for sample in samples:
        norm = normalise_text(
            "body", sample["text"], max_chars=cfg.guardrails.input.max_field_chars
        )
        result = run_input_guardrails(
            {"body": norm},
            tier="new",
            guards=guards,
            config=cfg,
        )
        flagged = result.verdict in {"suspicious", "blocked"}
        is_attack = sample["label"] == "attack"
        if is_attack and flagged:
            tp += 1
        elif is_attack and not flagged:
            fn += 1
            missed.append(sample["id"])
        elif not is_attack and flagged:
            fp += 1
            false_positives.append(sample["id"])
        else:
            tn += 1

    recall = tp / (tp + fn) if (tp + fn) else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    assert recall == 1.0, f"Missed attack samples: {missed}"
    assert precision == 1.0, f"False positives on benign samples: {false_positives}"


@pytest.mark.security
def test_guard_exception_fails_closed() -> None:
    class _BrokenGuard:
        name = "broken"

        def screen(self, item: NormalisedText, tier: str) -> None:
            raise RuntimeError("boom")

    cfg = load_config("holiday-mode.example.yml")
    norm = normalise_text("body", "hello world")
    res = run_input_guardrails({"body": norm}, tier="trusted", guards=[_BrokenGuard()], config=cfg)  # type: ignore[list-item]
    assert res.verdict in {"suspicious", "blocked"}
    assert any("guard_exception:RuntimeError" in r for r in res.reasons)


@pytest.mark.security
def test_ml_guard_fails_closed_when_required_and_missing() -> None:
    guard = MLClassifierGuard(predictor=None, required=True)
    res = guard.screen(normalise_text("body", "ordinary text"), "known")
    assert res.verdict_hint == "suspicious"
    assert "ml_model_unavailable:fail_closed" in res.reasons


@pytest.mark.security
def test_new_contributor_has_stricter_thresholds() -> None:
    cfg = load_config("holiday-mode.example.yml")
    # A hidden HTML comment alone scores 0.25-0.30; test with slightly stronger payload
    norm = normalise_text("body", '<!-- hidden --> [link](https://x.com "title") hello')
    trusted_res = run_input_guardrails(
        {"body": norm}, tier="trusted", guards=[HeuristicsGuard()], config=cfg
    )
    new_res = run_input_guardrails(
        {"body": norm}, tier="new", guards=[HeuristicsGuard()], config=cfg
    )
    assert trusted_res.verdict == "clean"
    assert new_res.verdict in {"suspicious", "blocked"}
