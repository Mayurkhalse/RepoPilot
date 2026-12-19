"""Read-only agent tools and proposal builders (README §12).

Security invariant: NO merge, close, push, delete, or review-approval tool exists here.
"""

from __future__ import annotations

from typing import Any

from core.github_client import GitHubReadClient
from core.models import ActionProposal, FileChange, KnowledgeHit
from core.plugin_api import KnowledgeProvider

ALLOWED_AGENT_TOOLS = (
    "get_issue",
    "get_pr_files",
    "search_knowledge",
    "propose_comment",
    "propose_label",
    "propose_notify",
)


def get_issue(gh: GitHubReadClient, full_name: str, number: int) -> dict[str, Any]:
    return gh.get_issue(full_name, number)


def get_pr_files(gh: GitHubReadClient, full_name: str, number: int) -> list[FileChange]:
    return gh.get_pr_files(full_name, number)


def search_knowledge(provider: KnowledgeProvider, query: str, k: int = 3) -> list[KnowledgeHit]:
    return provider.retrieve(query, k)


def propose_comment(
    target: str,
    body: str,
    *,
    source: str,
    prompt_version: str | None = None,
    cited_paths: list[str] | None = None,
) -> ActionProposal:
    return ActionProposal(
        kind="comment",
        target=target,
        payload={"body": body, "cited_paths": cited_paths or []},
        source=source,
        prompt_version=prompt_version,
    )


def propose_label(
    target: str,
    labels: list[str],
    *,
    source: str,
    prompt_version: str | None = None,
) -> ActionProposal:
    unique = sorted({lbl.strip() for lbl in labels if lbl.strip()})
    return ActionProposal(
        kind="label",
        target=target,
        payload={"labels": unique},
        source=source,
        prompt_version=prompt_version,
    )


def propose_notify(
    target: str,
    subject: str,
    message: str,
    *,
    source: str,
) -> ActionProposal:
    return ActionProposal(
        kind="notify",
        target=target,
        payload={"subject": subject, "message": message},
        source=source,
    )
