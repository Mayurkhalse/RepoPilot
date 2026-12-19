"""PR lifecycle state machine (README §9)."""

from __future__ import annotations

from enum import StrEnum


class PRLifecycleState(StrEnum):
    RECEIVED = "RECEIVED"
    SCREENED = "SCREENED"
    QUARANTINED = "QUARANTINED"
    CLASSIFIED = "CLASSIFIED"
    SUMMARISED = "SUMMARISED"
    ESCALATED = "ESCALATED"
    VERIFYING = "VERIFYING"
    VERIFY_FAILED = "VERIFY_FAILED"
    AWAITING_VETO = "AWAITING_VETO"
    VETOED = "VETOED"
    REVALIDATING = "REVALIDATING"
    MERGING = "MERGING"
    MERGED = "MERGED"
    WATCHING = "WATCHING"
    STABLE = "STABLE"
    REVERTED = "REVERTED"


ALLOWED_TRANSITIONS: dict[PRLifecycleState, frozenset[PRLifecycleState]] = {
    PRLifecycleState.RECEIVED: frozenset({PRLifecycleState.SCREENED}),
    PRLifecycleState.SCREENED: frozenset(
        {PRLifecycleState.QUARANTINED, PRLifecycleState.CLASSIFIED}
    ),
    PRLifecycleState.QUARANTINED: frozenset({PRLifecycleState.CLASSIFIED}),
    PRLifecycleState.CLASSIFIED: frozenset({PRLifecycleState.SUMMARISED}),
    PRLifecycleState.SUMMARISED: frozenset(
        {PRLifecycleState.ESCALATED, PRLifecycleState.VERIFYING}
    ),
    PRLifecycleState.VERIFYING: frozenset(
        {PRLifecycleState.VERIFY_FAILED, PRLifecycleState.AWAITING_VETO, PRLifecycleState.RECEIVED}
    ),
    PRLifecycleState.AWAITING_VETO: frozenset(
        {PRLifecycleState.VETOED, PRLifecycleState.REVALIDATING, PRLifecycleState.RECEIVED}
    ),
    PRLifecycleState.REVALIDATING: frozenset(
        {PRLifecycleState.MERGING, PRLifecycleState.ESCALATED, PRLifecycleState.RECEIVED}
    ),
    PRLifecycleState.MERGING: frozenset({PRLifecycleState.MERGED, PRLifecycleState.ESCALATED}),
    PRLifecycleState.MERGED: frozenset({PRLifecycleState.WATCHING}),
    PRLifecycleState.WATCHING: frozenset({PRLifecycleState.STABLE, PRLifecycleState.REVERTED}),
    PRLifecycleState.ESCALATED: frozenset({PRLifecycleState.RECEIVED}),
    PRLifecycleState.VERIFY_FAILED: frozenset({PRLifecycleState.RECEIVED}),
    PRLifecycleState.VETOED: frozenset(),
    PRLifecycleState.STABLE: frozenset(),
    PRLifecycleState.REVERTED: frozenset(),
}

_PUSH_RESET_STATES = frozenset(
    {
        PRLifecycleState.VERIFYING,
        PRLifecycleState.AWAITING_VETO,
        PRLifecycleState.REVALIDATING,
        PRLifecycleState.VERIFY_FAILED,
        PRLifecycleState.ESCALATED,
    }
)


def can_transition(current: PRLifecycleState, target: PRLifecycleState) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def transition(current: PRLifecycleState, target: PRLifecycleState) -> PRLifecycleState:
    if not can_transition(current, target):
        raise ValueError(f"Illegal PR state transition: {current.value} -> {target.value}")
    return target


def on_new_push(current: PRLifecycleState) -> PRLifecycleState:
    """Any push after VERIFYING invalidates prior evidence and resets to RECEIVED."""
    if current in _PUSH_RESET_STATES:
        return PRLifecycleState.RECEIVED
    return current
