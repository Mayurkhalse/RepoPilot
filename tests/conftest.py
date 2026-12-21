"""Shared pytest fixtures for RepoPilot test suites."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import Config, load_config
from core.ddb import InMemoryDynamoDBStore
from core.models import FileChange, KnowledgeHit, RepoRef
from core.s3 import InMemoryObjectStore


class FakeGitHubClient:
    """Reusable deterministic GitHub client test double for unit/integration tests."""

    def __init__(
        self,
        *,
        files: list[FileChange] | None = None,
        permissions: dict[str, str] | None = None,
        ci_status: str = "pass",
        pull_requests: dict[int, dict[str, Any]] | None = None,
    ) -> None:
        self.comments: list[tuple[str, int, str]] = []
        self.labels: list[tuple[str, int, list[str]]] = []
        self.merges: list[tuple[str, int, str]] = []
        self.issues_created: list[tuple[str, str, str]] = []
        self._files = files or []
        self._permissions = permissions or {"maintainer": "admin"}
        self._ci_status = ci_status
        self._pull_requests = pull_requests or {}

    def get_issue(self, full_name: str, number: int) -> dict[str, Any]:
        return {"number": number, "title": f"Issue #{number}"}

    def get_pull_request(self, full_name: str, number: int) -> dict[str, Any]:
        if number in self._pull_requests:
            return dict(self._pull_requests[number])
        return {"number": number, "head": {"sha": f"sha-head-{number}"}}

    def get_pr_files(self, full_name: str, number: int) -> list[FileChange]:
        return list(self._files)

    def get_user_permission(self, full_name: str, username: str) -> str:
        return self._permissions.get(username, "none")

    def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
        return self._ci_status

    def post_comment(self, full_name: str, number: int, body: str) -> dict[str, Any]:
        self.comments.append((full_name, number, body))
        return {"id": len(self.comments)}

    def add_labels(self, full_name: str, number: int, labels: list[str]) -> list[str]:
        self.labels.append((full_name, number, list(labels)))
        return list(labels)

    def create_issue(self, full_name: str, title: str, body: str) -> dict[str, Any]:
        self.issues_created.append((full_name, title, body))
        return {"number": 100 + len(self.issues_created)}

    def merge_pull_request(
        self,
        full_name: str,
        number: int,
        *,
        expected_sha: str,
        method: str = "squash",
        commit_title: str = "",
    ) -> dict[str, Any]:
        self.merges.append((full_name, number, expected_sha))
        return {"sha": f"merged-{number}-{expected_sha[:6]}"}


class FakeKnowledgeProvider:
    """Reusable deterministic KnowledgeProvider test double."""

    name = "fake_knowledge"

    def __init__(self, hits: list[KnowledgeHit] | None = None) -> None:
        self._hits = hits or []

    def index(self, repo: RepoRef) -> None:
        return None

    def retrieve(self, query: str, k: int) -> list[KnowledgeHit]:
        return self._hits[:k]


@pytest.fixture
def example_config() -> Config:
    return load_config("holiday-mode.example.yml")


@pytest.fixture
def ddb_store() -> InMemoryDynamoDBStore:
    return InMemoryDynamoDBStore()


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def fake_gh() -> FakeGitHubClient:
    return FakeGitHubClient()
