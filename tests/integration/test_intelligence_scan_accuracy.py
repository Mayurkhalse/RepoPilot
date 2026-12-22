"""Regression tests for Intelligence Scan Accuracy & Completeness remediation."""

from __future__ import annotations

import base64
from typing import Any

import pytest

from core.ddb import InMemoryDynamoDBStore
from core.github_client import GitHubRESTClient
from core.intelligence.jobs import handle_intelligence_job, run_repository_scan
from core.intelligence.knowledge import RepoKnowledgeGraph


def _make_gh_stub(
    tree_payload: dict[str, Any],
    blobs: dict[str, str],
) -> GitHubRESTClient:
    client = GitHubRESTClient.__new__(GitHubRESTClient)

    def _fake_request(method: str, path: str, **_kwargs: Any) -> Any:
        del method
        if "/git/trees/" in path:
            return tree_payload
        if "/contents/" in path:
            rel = path.split("/contents/", 1)[1].split("?", 1)[0]
            if rel not in blobs:
                return {}
            encoded = base64.b64encode(blobs[rel].encode("utf-8")).decode("ascii")
            return {"encoding": "base64", "content": encoded}
        return {}

    client._request = _fake_request  # type: ignore[method-assign]
    return client


def test_zero_coupling_files_excluded_from_hotspots() -> None:
    graph = RepoKnowledgeGraph("1504745696")
    graph.index_file("README.md", "# repopilot-test\n")
    arch = graph.analyze_architecture()
    assert arch["fileCount"] == 1
    assert arch["edgeCount"] == 0
    assert arch["hotspots"] == []


def test_genuine_dependency_hotspots_ranked_deterministically() -> None:
    graph = RepoKnowledgeGraph("42")
    graph.index_file("core.py", "def helper():\n    return 1\n")
    graph.index_file("a.py", "import core\n")
    graph.index_file("b.py", "import core\n")
    graph.index_file("README.md", "# Docs\n")
    arch = graph.analyze_architecture()
    paths = [h["path"] for h in arch["hotspots"]]
    assert "README.md" not in paths
    assert paths[0] == "core.py"
    assert arch["hotspots"][0]["inDegree"] == 2
    assert paths[1:] == ["a.py", "b.py"]


def test_snapshot_complete_vs_truncated_and_limits() -> None:
    # 1. Complete normal snapshot
    gh_ok = _make_gh_stub(
        {"truncated": False, "tree": [{"path": "README.md", "type": "blob", "size": 16}]},
        {"README.md": "# repopilot-test"},
    )
    snap_ok = gh_ok.get_repo_source_snapshot_with_meta("org/r", "HEAD")
    assert snap_ok["complete"] is True
    assert snap_ok["partial"] is False
    assert snap_ok["eligible_files"] == 1
    assert snap_ok["fetched_files"] == 1
    assert snap_ok["skipped_files"] == 0
    # Backwards-compatible wrapper still returns plain dict[str, str]
    assert gh_ok.get_repo_source_snapshot("org/r", "HEAD") == {"README.md": "# repopilot-test"}

    # 2. GitHub tree truncated
    gh_trunc = _make_gh_stub(
        {"truncated": True, "tree": [{"path": "a.py", "type": "blob", "size": 5}]},
        {"a.py": "x=1\n"},
    )
    snap_trunc = gh_trunc.get_repo_source_snapshot_with_meta("org/r", "HEAD")
    assert snap_trunc["complete"] is False
    assert snap_trunc["partial"] is True
    assert snap_trunc["tree_truncated"] is True

    # 3. Max file count reached
    gh_max_files = _make_gh_stub(
        {
            "truncated": False,
            "tree": [
                {"path": "a.py", "type": "blob", "size": 4},
                {"path": "b.py", "type": "blob", "size": 4},
            ],
        },
        {"a.py": "x=1\n", "b.py": "y=2\n"},
    )
    snap_mf = gh_max_files.get_repo_source_snapshot_with_meta("org/r", "HEAD", max_files=1)
    assert snap_mf["partial"] is True
    assert snap_mf["max_files_reached"] is True
    assert snap_mf["fetched_files"] == 1
    assert snap_mf["skip_reasons"]["max_files_limit"] == 1

    # 4. Total byte limit reached
    gh_max_bytes = _make_gh_stub(
        {
            "truncated": False,
            "tree": [
                {"path": "a.py", "type": "blob", "size": 10},
                {"path": "b.py", "type": "blob", "size": 10},
            ],
        },
        {"a.py": "a" * 10, "b.py": "b" * 10},
    )
    snap_mb = gh_max_bytes.get_repo_source_snapshot_with_meta("org/r", "HEAD", max_total_bytes=12)
    assert snap_mb["partial"] is True
    assert snap_mb["max_bytes_reached"] is True
    assert snap_mb["skip_reasons"]["max_total_bytes_limit"] == 1

    # 5. Individual oversized file skipped
    gh_big = _make_gh_stub(
        {
            "truncated": False,
            "tree": [
                {"path": "ok.py", "type": "blob", "size": 4},
                {"path": "huge.py", "type": "blob", "size": 200_000},
            ],
        },
        {"ok.py": "x=1\n", "huge.py": "x" * 200_000},
    )
    snap_big = gh_big.get_repo_source_snapshot_with_meta("org/r", "HEAD")
    assert snap_big["partial"] is True
    assert snap_big["fetched_files"] == 1
    assert snap_big["skip_reasons"]["file_too_large"] == 1


def test_partial_scan_status_and_failure_preserves_last_known_good() -> None:
    store = InMemoryDynamoDBStore()
    # Seed good scan
    run_repository_scan(
        store=store,
        repo_id="77",
        files={"core.py": "def f():\n    return 1\n", "app.py": "import core\n"},
        sha="1111111",
        trigger="seed",
    )
    good_arch = store.get_item("REPO#77", "INTEL#ARCH")
    assert good_arch is not None and good_arch["data"]["fileCount"] == 2

    # Partial snapshot persists `completed_partial` with completeness metadata
    handle_intelligence_job(
        {"job_type": "repository_scan", "repo_id": "77", "payload": {"sha": "2222222"}},
        store=store,
        repo_source_fetcher=lambda _r, _s: {
            "files": {"a.py": "x = 1\n"},
            "complete": False,
            "partial": True,
            "tree_truncated": True,
            "max_files_reached": False,
            "max_bytes_reached": False,
            "eligible_files": 50,
            "fetched_files": 1,
            "skipped_files": 49,
            "skip_reasons": {"max_files_limit": 49},
        },
    )
    latest_partial = store.get_item("REPO#77", "INTEL#SCAN#LATEST")
    assert latest_partial is not None
    assert latest_partial["status"] == "completed_partial"
    assert latest_partial["partial"] is True
    assert latest_partial["treeTruncated"] is True
    assert latest_partial["eligibleFiles"] == 50
    assert latest_partial["skippedFiles"] == 49

    # GitHub API failure preserves previous INTEL#ARCH
    prev_arch = store.get_item("REPO#77", "INTEL#ARCH")
    with pytest.raises(RuntimeError, match="rate_limit"):
        handle_intelligence_job(
            {"job_type": "repository_scan", "repo_id": "77", "payload": {"sha": "3333333"}},
            store=store,
            repo_source_fetcher=lambda _r, _s: (_ for _ in ()).throw(RuntimeError("rate_limit")),
        )
    assert store.get_item("REPO#77", "INTEL#ARCH") == prev_arch
    latest_failed = store.get_item("REPO#77", "INTEL#SCAN#LATEST")
    assert latest_failed is not None and latest_failed["status"] == "failed"
