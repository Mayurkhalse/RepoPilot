"""Typed agent workflow state (README §12)."""

from __future__ import annotations

from typing import Literal, TypedDict

from core.models import (
    ActionProposal,
    Classification,
    DuplicateCandidate,
    ItemRef,
    KnowledgeHit,
    PRFacts,
    RepoRef,
)


class AgentState(TypedDict, total=False):
    repo: RepoRef
    item: ItemRef
    mode: Literal["normal", "restricted"]
    screened_text: dict[str, str]
    facts: PRFacts | None
    classification: Classification | None
    knowledge_hits: list[KnowledgeHit]
    duplicate_candidates: list[DuplicateCandidate]
    suggested_labels: list[str]
    summary: str | None
    risk_flags: list[str]
    draft_reply: str | None
    proposals: list[ActionProposal]
    prompt_version: str
    back_on: str
    reply_allowed: bool
    duplicate_threshold: float
    error: str | None
