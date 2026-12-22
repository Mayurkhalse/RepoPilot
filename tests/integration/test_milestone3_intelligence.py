"""Tests for Milestone 3 Advanced Intelligence (F12–F23) and security isolation."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.intelligence.docs_intel import analyze_docs
from core.intelligence.feedback import summarize_feedback
from core.intelligence.health import compute_health_metrics, summarize_contributors
from core.intelligence.knowledge import RepoKnowledgeGraph
from core.intelligence.post_merge import correlate_post_merge_failure
from core.intelligence.sandbox import (
    SandboxRunner,
    build_sanitized_env,
    detect_languages,
)
from core.intelligence.test_gen import generate_test_proposal
from core.s3 import InMemoryObjectStore


def test_sandbox_isolation_env_scrubbing_and_traversal_block(monkeypatch: Any) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "secret-pem")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "secret-key")
    env = build_sanitized_env()
    assert "DATABASE_URL" not in env
    assert "GITHUB_APP_PRIVATE_KEY" not in env
    assert "TOKEN_ENCRYPTION_KEY" not in env

    runner = SandboxRunner()
    # Traversal rejected
    bad = runner.run(language="python", check_name="syntax", files={"../escape.py": "x = 1\n"})
    assert bad.status == "error" and "traversal" in bad.output_excerpt.lower()

    # Disallowed check rejected
    dis = runner.run(language="python", check_name="rm_rf", files={"a.py": "x = 1\n"})
    assert dis.status == "error" and "Disallowed" in dis.output_excerpt

    # Cancellation respected
    ev = threading.Event()
    ev.set()
    canc = runner.run(
        language="python", check_name="syntax", files={"a.py": "x = 1\n"}, cancel_event=ev
    )
    assert canc.status == "cancelled"

    # Valid Python syntax check passes inside isolated temp workspace
    ok = runner.run(language="python", check_name="syntax", files={"ok.py": "x = 1 + 2\n"})
    assert ok.status == "passed" and ok.exit_code == 0

    # Invalid Python syntax fails cleanly
    fail = runner.run(language="python", check_name="syntax", files={"bad.py": "def (:\n"})
    assert fail.status == "failed"

    assert detect_languages(["a.py", "b.ts", "c.go", "d.rs", "e.java"]) == [
        "go",
        "java",
        "javascript",
        "python",
        "rust",
    ]

    # Default-disabled execution rejects all non-syntax checks
    for lang, chk in [
        ("python", "pytest"),
        ("javascript", "test"),
        ("go", "test"),
        ("rust", "test"),
        ("java", "test"),
    ]:
        blocked = runner.run(language=lang, check_name=chk, files={"a.py": "x = 1\n"})
        assert (
            blocked.status == "error"
            and "SANDBOX_EXECUTION_ENABLED=false" in blocked.output_excerpt
        )


def test_generated_tests_syntax_validation_and_non_overwrite() -> None:
    # Deterministic safe proposal
    p = generate_test_proposal(
        source_path="core/math_utils.py",
        source_code="def add(a, b): return a + b\n",
        existing_test_paths={"tests/generated/test_rp_generated_math_utils.py"},
        run_in_sandbox=True,
    )
    assert p.file_path.endswith("_new.py")
    assert p.status == "syntax_valid"

    # Invalid LLM-returned syntax rejected
    class _BadLLM:
        def invoke_json(self, _prompt: str) -> dict[str, Any]:
            return {"test_code": "def broken(:\n", "rationale": "bad"}

    bad = generate_test_proposal(
        source_path="core/x.py",
        source_code="pass\n",
        llm_client=_BadLLM(),
    )
    assert bad.status == "syntax_invalid"


def test_knowledge_graph_incremental_cycles_rename_delete_and_impact() -> None:
    g = RepoKnowledgeGraph("42")
    g.index_file("pkg/a.py", "from pkg import b\nimport pkg.b\n")
    g.index_file("pkg/b.py", "import pkg.a\ndef helper():\n    return 1\n")
    g.index_file("pkg/c.py", "import pkg.a\n")
    g.resolve_internal_edges()
    cycles = g.find_cycles()
    assert len(cycles) >= 1
    assert "pkg/c.py" in g.change_impact(["pkg/a.py"])

    # Rename cleans up old node & edges
    g.rename_file("pkg/b.py", "pkg/b2.py", "def helper2():\n    return 2\n")
    assert "file:pkg/b.py" not in g.nodes
    assert "file:pkg/b2.py" in g.nodes
    assert g.find_cycles() == []

    g.remove_file("pkg/c.py")
    assert "file:pkg/c.py" not in g.nodes


def test_docs_health_contributors_post_merge_and_feedback() -> None:
    docs = analyze_docs(
        {
            "mod.py": (
                'def documented():\n    """Ok."""\n    return 1\n\n'
                "def undocumented():\n    return 2\n"
            )
        }
    )
    assert docs["totalPublicSymbols"] == 2
    assert docs["documentedSymbols"] == 1
    assert docs["documentationCoverageRatio"] == 0.5
    assert docs["findings"][0]["symbol"] == "undocumented"

    health = compute_health_metrics(
        file_paths=["src/a.py", "tests/test_a.py"],
        doc_coverage_ratio=0.5,
        ci_pass_count=4,
        ci_total_count=5,
        quarantined_count=1,
        dead_jobs_count=0,
        cycle_count=1,
    )
    assert health["metrics"]["testToCodeFileRatio"] == 1.0
    assert health["metrics"]["ciPassRate"] == 0.8
    assert len(health["warnings"]) == 2

    contrib = summarize_contributors(
        prs=[{"author": "bob", "approvals": [{"user": "alice"}]}],
        issues=[{"author": "carol"}],
    )
    assert [c["login"] for c in contrib["collaborators"]] == ["alice", "bob", "carol"]

    prop = correlate_post_merge_failure(
        repo_id="42",
        recent_merges=[{"pr_number": 9, "merge_sha": "abcdef123456"}],
        failure_sha="abcdef123456",
        ci_conclusion="failure",
    )
    assert prop is not None
    assert prop.requires_human_approval is True
    assert prop.auto_merge_allowed is False
    assert "Exact commit match" in prop.correlation_note

    fb = summarize_feedback([{"signal_kind": "vetoed"}, {"signal_kind": "vetoed"}])
    assert fb["totalSignals"] == 2 and fb["policyMutationMode"] == "advisory_only"


@pytest.mark.integration
def test_intelligence_api_end_to_end_and_repo_isolation() -> None:
    ddb = InMemoryDynamoDBStore()
    obj = InMemoryObjectStore()
    auth = InMemoryAuthStore()
    persist_installation_binding(ddb, repo_id="42", full_name="org/a", installation_id=1)
    persist_installation_binding(ddb, repo_id="99", full_name="other/b", installation_id=2)
    settings = AppSettings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="development",
        WORKER_ENABLED=False,
        REPOPILOT_LLM_PROVIDER="none",
        GITHUB_OAUTH_CLIENT_ID="cid",
        GITHUB_OAUTH_CLIENT_SECRET="csec",  # noqa: S106
        DASHBOARD_ORIGIN="http://localhost:3000",
    )
    app = create_app(settings, store=ddb, object_store=obj, auth_store=auth)
    with TestClient(app) as client:
        r_login = client.get("/api/auth/login", follow_redirects=False)
        state = r_login.headers["location"].split("state=")[1].split("&")[0]
        client.app.state.oauth_exchange_fn = lambda **_kw: (  # type: ignore[attr-defined]
            {"id": 1, "login": "alice", "avatar_url": ""},
            {"42": "admin"},
        )
        assert (
            client.get(
                f"/api/auth/callback?code=ok&state={state}", follow_redirects=False
            ).status_code
            == 302
        )
        csrf = client.get("/api/auth/me").json()["user"]["csrfToken"]
        headers = {"X-CSRF-Token": csrf}

        # Cross-repo isolation enforced on intelligence endpoints
        assert client.get("/api/repos/99/intelligence/architecture").status_code == 403

        # Scan populates graph, docs, health, languages
        r_scan = client.post(
            "/api/repos/42/intelligence/scan",
            json={
                "files": {
                    "pkg/a.py": "def foo():\n    return 1\n",
                    "tests/test_a.py": "import pkg.a\n",
                },
                "changed_files": ["pkg/a.py"],
            },
            headers=headers,
        )
        assert r_scan.status_code == 200
        assert "tests/test_a.py" in r_scan.json()["architecture"]["impactedByChange"]
        assert client.get("/api/repos/42/intelligence/architecture").status_code == 200
        assert client.get("/api/repos/42/intelligence/docs").status_code == 200
        assert client.get("/api/repos/42/intelligence/health").status_code == 200
        assert client.get("/api/repos/42/intelligence/contributors").status_code == 200
        assert client.get("/api/repos/42/intelligence/languages").json()["detected"] == ["python"]

        # Sandbox run: non-syntax execution rejected (403) when SANDBOX_EXECUTION_ENABLED=false
        r_sb_denied = client.post(
            "/api/repos/42/intelligence/sandbox-runs",
            json={"language": "python", "check_name": "pytest", "files": {"ok.py": "x = 1\n"}},
            headers=headers,
        )
        assert r_sb_denied.status_code == 403
        assert r_sb_denied.json()["detail"] == "sandbox_execution_disabled"

        # Sandbox run: syntax-only check permitted even with default flag
        r_sb = client.post(
            "/api/repos/42/intelligence/sandbox-runs",
            json={"language": "python", "check_name": "syntax", "files": {"ok.py": "x = 1\n"}},
            headers=headers,
        )
        assert r_sb.status_code == 200 and r_sb.json()["run"]["status"] == "passed"
        sb_page = client.get("/api/repos/42/intelligence/sandbox-runs?limit=1&offset=0").json()
        assert len(sb_page["runs"]) == 1 and sb_page["total"] == 1 and sb_page["limit"] == 1

        # Generated test proposal
        r_gt = client.post(
            "/api/repos/42/intelligence/generated-tests",
            json={"source_path": "pkg/a.py", "source_code": "def foo(): return 1\n"},
            headers=headers,
        )
        assert r_gt.status_code == 200 and r_gt.json()["test"]["status"] == "syntax_valid"

        # Post-merge evaluate idempotency
        r_pm1 = client.post(
            "/api/repos/42/intelligence/post-merge/evaluate",
            json={
                "pr_number": 12,
                "merge_sha": "abc1234567",
                "failure_sha": "abc1234567",
                "ci_conclusion": "failure",
            },
            headers=headers,
        )
        assert (
            r_pm1.status_code == 200 and r_pm1.json()["proposal"]["requiresHumanApproval"] is True
        )
        r_pm2 = client.post(
            "/api/repos/42/intelligence/post-merge/evaluate",
            json={
                "pr_number": 12,
                "merge_sha": "abc1234567",
                "failure_sha": "abc1234567",
                "ci_conclusion": "failure",
            },
            headers=headers,
        )
        assert r_pm2.json()["idempotentHit"] is True

        # Feedback recording
        r_fb = client.post(
            "/api/repos/42/intelligence/feedback",
            json={"item_ref": "pr#12", "signal_kind": "vetoed", "note": "flaky"},
            headers=headers,
        )
        assert r_fb.status_code == 200
        assert client.get("/api/repos/42/intelligence/feedback").json()["totalSignals"] == 1
