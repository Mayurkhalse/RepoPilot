"""Maintainer Feedback Recording & Preference Aggregation (F23).

Records structured signals (approvals, vetoes, quarantine releases, label corrections) for
repository insight without automatically relaxing any hard-floor safety rule.
"""

from __future__ import annotations

from collections import Counter
from typing import Any


def summarize_feedback(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize recorded maintainer feedback signals without mutating safety policies."""
    counts = Counter(str(e.get("signal_kind") or e.get("signalKind") or "other") for e in events)
    return {
        "totalSignals": len(events),
        "bySignalKind": dict(counts),
        "policyMutationMode": "advisory_only",
        "recent": events[:20],
    }
