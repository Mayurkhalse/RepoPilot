"""GitHub write action plugins executed only inside action_executor."""

from __future__ import annotations

from core.github_client import GitHubWriteClient
from core.models import ActionProposal, ActionResult


class CommentAction:
    name = "comment"
    kind = "comment"

    def execute(
        self, repo_full_name: str, number: int, proposal: ActionProposal, gh: GitHubWriteClient
    ) -> ActionResult:
        body = str(proposal.payload.get("body", ""))
        resp = gh.post_comment(repo_full_name, number, body)
        return ActionResult(
            allowed=True,
            executed=True,
            kind="comment",
            target=proposal.target,
            rule="executed",
            reason="comment posted",
            external_id=str(resp.get("id", "")),
        )


class LabelAction:
    name = "label"
    kind = "label"

    def execute(
        self, repo_full_name: str, number: int, proposal: ActionProposal, gh: GitHubWriteClient
    ) -> ActionResult:
        labels = [str(lbl) for lbl in (proposal.payload.get("labels") or [])]
        applied = gh.add_labels(repo_full_name, number, labels)
        return ActionResult(
            allowed=True,
            executed=True,
            kind="label",
            target=proposal.target,
            rule="executed",
            reason=f"applied labels: {applied}",
        )
