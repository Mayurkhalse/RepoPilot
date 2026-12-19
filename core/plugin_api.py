"""Plugin protocols for all RepoPilot pipeline stages (README §6)."""

from __future__ import annotations

from typing import Any, Protocol

from core.models import (
    ActionProposal,
    ActionResult,
    Classification,
    Decision,
    Evidence,
    GuardResult,
    ItemContext,
    KnowledgeHit,
    NormalisedText,
    PRFacts,
    RepoRef,
)


class InputGuard(Protocol):
    name: str

    def screen(self, item: NormalisedText, tier: str) -> GuardResult: ...


class Classifier(Protocol):
    name: str

    def classify(self, facts: PRFacts, config: Any) -> Classification: ...


class VerifyContext(Protocol):
    repo: RepoRef
    github_client: Any


class Verifier(Protocol):
    name: str
    provides: str

    def verify(self, facts: PRFacts, ctx: VerifyContext) -> Evidence: ...


class OutputGuard(Protocol):
    name: str

    def check(self, proposal: ActionProposal, ctx: ItemContext) -> Decision: ...


class KnowledgeProvider(Protocol):
    name: str

    def index(self, repo: RepoRef) -> None: ...

    def retrieve(self, query: str, k: int) -> list[KnowledgeHit]: ...


class Action(Protocol):
    name: str
    kind: str

    def execute(self, proposal: ActionProposal, gh: Any) -> ActionResult: ...
