"""Comprehensive tests for the Final v1.0 Completion Sprint (F7, F15, F16, F17, F19, F22, F23)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.auth import InMemoryAuthStore
from app.main import create_app
from app.settings import AppSettings
from core.ddb import InMemoryDynamoDBStore, persist_installation_binding
from core.digest_delivery import deliver_digest_email, deliver_digest_github_issue
from core.email_provider import NoopEmailProvider, ResendEmailProvider
from core.intelligence.feedback import generate_advisory_suggestions, summarize_feedback
from core.intelligence.knowledge import RepoKnowledgeGraph
from core.s3 import InMemoryObjectStore


def _sign(body: bytes, key: str) -> str:
    return "sha256=" + hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()


class _FakeQueue:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._dedup: set[str] = set()

    def send_fifo(self, *, body: str, message_group_id: str, deduplication_id: str) -> str:
        if deduplication_id in self._dedup:
            return f"dedup-{deduplication_id}"
        self._dedup.add(deduplication_id)
        self.sent.append(
            {
                "groupKey": message_group_id,
                "dedupKey": deduplication_id,
                "payload": json.loads(body),
            }
        )
        return str(len(self.sent))

    def enqueue_webhook_atomic(
        self, *, delivery_id: str, event_name: str, group_key: str, envelope: dict[str, Any]
    ) -> tuple[bool, str]:
        del event_name
        jid = self.send_fifo(
            body=json.dumps(envelope),
            message_group_id=group_key,
            deduplication_id=f"wh#{delivery_id}",
        )
        return (not jid.startswith("dedup-")), jid


def test_multifile_intelligence_graph_cycles_hotspots_and_impact() -> None:
    files = {
        "pkg/core.py": '"""Core."""\ndef base():\n    return 1\n\ndef _priv():\n    return 2\n',
        "pkg/a.py": "import pkg.core\nimport pkg.b\n",
        "pkg/b.py": "import pkg.core\nimport pkg.a\n",
        "pkg/isolated.py": "def standalone():\n    return 42\n",
        "README.md": "# Multi-file test repo\n",
    }
    graph = RepoKnowledgeGraph("900")
    for path, content in files.items():
        graph.index_file(path, content)
    arch = graph.analyze_architecture(changed_files=["pkg/core.py"])
    assert arch["fileCount"] == 5
    assert arch["edgeCount"] >= 4
    assert len(arch["cycles"]) == 1
    hotspot_paths = [h["path"] for h in arch["hotspots"]]
    assert "README.md" not in hotspot_paths
    assert "pkg/isolated.py" not in hotspot_paths
    assert hotspot_paths == ["pkg/a.py", "pkg/b.py", "pkg/core.py"]
    assert set(arch["impactedByChange"]) >= {"pkg/a.py", "pkg/b.py"}


def test_f15_out_of_order_ci_failure_backfills_on_merge_webhook() -> None:
    store = InMemoryDynamoDBStore()
    queue = _FakeQueue()
    webhook_key = "wh-secret-key"
    app = create_app(
        settings=AppSettings(
            _env_file=None,  # type: ignore[call-arg]
            APP_ENV="development",
            GITHUB_WEBHOOK_SECRET=webhook_key,
            WORKER_ENABLED=False,
        ),
        store=store,
        object_store=InMemoryObjectStore(),
        job_queue=queue,
        auth_store=InMemoryAuthStore(),
    )
    merge_sha = "d" * 40
    with TestClient(app) as client:
        # 1. Failing check_run arrives BEFORE pull_request closed/merged webhook
        ci_body = json.dumps(
            {
                "action": "completed",
                "check_run": {"conclusion": "failure", "head_sha": merge_sha},
                "repository": {"id": 555, "full_name": "org/r", "default_branch": "main"},
            }
        ).encode("utf-8")
        r_ci = client.post(
            "/webhooks/github",
            content=ci_body,
            headers={
                "X-Hub-Signature-256": _sign(ci_body, webhook_key),
                "X-GitHub-Delivery": "del-ci-early",
                "X-GitHub-Event": "check_run",
            },
        )
        assert r_ci.status_code == 202
        assert store.get_item("REPO#555", f"INTEL#CI_FAIL#{merge_sha}") is not None
        assert not any(j["payload"].get("job_type") == "post_merge_evaluation" for j in queue.sent)

        # 2. Merged PR webhook arrives later (still no holiday session!) -> backfills job
        pr_body = json.dumps(
            {
                "action": "closed",
                "pull_request": {
                    "number": 12,
                    "merged": True,
                    "merge_commit_sha": merge_sha,
                    "head": {"sha": "e" * 40},
                    "base": {"ref": "main"},
                },
                "repository": {"id": 555, "full_name": "org/r", "default_branch": "main"},
            }
        ).encode("utf-8")
        r_pr = client.post(
            "/webhooks/github",
            content=pr_body,
            headers={
                "X-Hub-Signature-256": _sign(pr_body, webhook_key),
                "X-GitHub-Delivery": "del-pr-late",
                "X-GitHub-Event": "pull_request",
            },
        )
        assert r_pr.status_code == 200
        assert any(j["payload"].get("job_type") == "post_merge_evaluation" for j in queue.sent)


def test_f7_email_provider_and_idempotent_digest_delivery() -> None:
    store = InMemoryDynamoDBStore()
    persist_installation_binding(store, repo_id="42", full_name="org/alpha", installation_id=7)

    # Disabled by default
    noop_res = deliver_digest_email(
        store=store,
        email_provider=NoopEmailProvider(),
        repo_id="42",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Summary",
        enabled=False,
    )
    assert noop_res.status == "skipped_disabled"
    assert (
        deliver_digest_github_issue(
            store=store,
            repo_id="42",
            session_id="s1",
            title="Welcome back",
            markdown_body="Summary",
            enabled=False,
        )["status"]
        == "skipped_disabled"
    )

    # Resend provider success & idempotent repeat
    calls = 0

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["Authorization"] == "Bearer test-resend-key"
        return httpx.Response(200, json={"id": "email_123"})

    provider = ResendEmailProvider(
        api_key="test-resend-key",
        from_address="noreply@example.com",
        enabled=True,
        transport=httpx.MockTransport(_mock_transport),
    )
    r1 = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="42",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Summary",
        enabled=True,
    )
    r2 = deliver_digest_email(
        store=store,
        email_provider=provider,
        repo_id="42",
        session_id="s1",
        to_address="dev@example.com",
        subject="Digest",
        text_body="Summary",
        enabled=True,
    )
    assert r1.sent is True and r1.message_id == "email_123"
    assert r2.sent is True and calls == 1  # idempotent!

    # GitHub Issue delivery idempotency
    issue_calls = 0

    class _FakeIssueGH:
        def create_issue(self, full_name: str, *, title: str, body: str) -> dict[str, Any]:
            nonlocal issue_calls
            del full_name, title, body
            issue_calls += 1
            return {"html_url": "https://github.com/org/alpha/issues/99"}

        def close(self) -> None:
            pass

    i1 = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s1",
        title="Welcome back",
        markdown_body="Summary",
        enabled=True,
        gh_write_factory=lambda _r, _i: _FakeIssueGH(),
    )
    i2 = deliver_digest_github_issue(
        store=store,
        repo_id="42",
        session_id="s1",
        title="Welcome back",
        markdown_body="Summary",
        enabled=True,
        gh_write_factory=lambda _r, _i: _FakeIssueGH(),
    )
    assert i1["status"] == "delivered" and i1["issueUrl"].endswith("/issues/99")
    assert i2.get("idempotentHit") is True and issue_calls == 1


def test_f23_advisory_suggestions_never_auto_apply() -> None:
    events = [{"signal_kind": "vetoed"} for _ in range(3)] + [
        {"signal_kind": "quarantine_released"} for _ in range(3)
    ]
    suggestions = generate_advisory_suggestions(events, repo_id="42")
    assert len(suggestions) == 2
    assert all(s["policyMutationMode"] == "advisory_only" for s in suggestions)
    assert all(s["autoApplyAllowed"] is False for s in suggestions)
    summary = summarize_feedback(events, repo_id="42")
    assert len(summary["suggestions"]) == 2


def test_new_v1_feature_flags_default_false() -> None:
    cfg = AppSettings(_env_file=None)  # type: ignore[call-arg]
    assert cfg.digest_github_issue_enabled is False
    assert cfg.email_notifications_enabled is False
    assert cfg.merge_executor_enabled is False
    assert cfg.sandbox_execution_enabled is False
    assert cfg.merge_executor_require_distinct_approver is True
