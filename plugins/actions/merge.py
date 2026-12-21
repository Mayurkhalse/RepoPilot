"""Protocol-compliant merge action plugin (README §5.12, §6, §10).

Strictly delegates all eligibility checks, SHA verification, and explicit
maintainer approval gating to `functions.merge_executor.handler.execute_merge`.
"""

from __future__ import annotations

from core.config import Config
from core.ddb import DynamoDBStore
from core.github_client import GitHubWriteClient
from core.models import (
    ActionProposal,
    ActionResult,
    Classification,
    Evidence,
    MergeJob,
    PRFacts,
    RepoState,
)
from functions.merge_executor.handler import execute_merge


class MergeAction:
    """Executes policy-approved, explicitly confirmed, SHA-bound pull request merges."""

    name = "merge"
    kind = "merge"

    def __init__(
        self,
        store: DynamoDBStore | None = None,
        *,
        require_explicit_approval: bool = True,
    ) -> None:
        self._store = store
        self._require_explicit_approval = require_explicit_approval

    def execute(self, proposal: ActionProposal, gh: GitHubWriteClient) -> ActionResult:
        if proposal.kind != "merge":
            return ActionResult(
                allowed=False,
                executed=False,
                kind=proposal.kind,
                target=proposal.target,
                rule="merge_action.kind_mismatch",
                reason=f"MergeAction cannot execute '{proposal.kind}'",
            )

        payload = proposal.payload
        required_keys = (
            "repo_full_name",
            "job",
            "facts",
            "classification",
            "evidence",
            "config",
            "state",
        )
        missing = [k for k in required_keys if k not in payload]
        if missing:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="merge",
                target=proposal.target,
                rule="merge_action.missing_fields",
                reason=f"missing required merge inputs (fail closed): {missing}",
            )

        try:
            job = (
                payload["job"]
                if isinstance(payload["job"], MergeJob)
                else MergeJob.model_validate(payload["job"])
            )
            facts = (
                payload["facts"]
                if isinstance(payload["facts"], PRFacts)
                else PRFacts.model_validate(payload["facts"])
            )
            cls = (
                payload["classification"]
                if isinstance(payload["classification"], Classification)
                else Classification.model_validate(payload["classification"])
            )
            evidence = [
                ev if isinstance(ev, Evidence) else Evidence.model_validate(ev)
                for ev in payload["evidence"]
            ]
            cfg = (
                payload["config"]
                if isinstance(payload["config"], Config)
                else Config.model_validate(payload["config"])
            )
            state = (
                payload["state"]
                if isinstance(payload["state"], RepoState)
                else RepoState.model_validate(payload["state"])
            )
        except Exception as exc:  # noqa: BLE001 - fail closed
            return ActionResult(
                allowed=False,
                executed=False,
                kind="merge",
                target=proposal.target,
                rule="merge_action.invalid_inputs",
                reason=f"invalid merge payload: {type(exc).__name__}",
            )

        store = self._store
        if store is None:
            return ActionResult(
                allowed=False,
                executed=False,
                kind="merge",
                target=proposal.target,
                rule="merge_action.store_unavailable",
                reason="trusted constructor-injected store required (fail closed)",
            )

        require_explicit = self._require_explicit_approval
        result = execute_merge(
            repo_full_name=str(payload["repo_full_name"]),
            job=job,
            facts=facts,
            cls=cls,
            evidence=evidence,
            cfg=cfg,
            state=state,
            gh_write=gh,
            require_explicit_approval=require_explicit,
            store=store,
        )
        return ActionResult(
            allowed=result.decision.allowed,
            executed=result.merged,
            kind="merge",
            target=proposal.target,
            rule=result.decision.rule,
            reason=result.decision.reason,
            external_id=result.merge_commit_sha,
        )
