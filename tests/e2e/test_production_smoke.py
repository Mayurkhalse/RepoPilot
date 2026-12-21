"""Read-only production smoke checks (excluded from default pytest; run with `-m live`)."""

from __future__ import annotations

import os

import httpx
import pytest


@pytest.mark.live
def test_production_healthz_smoke() -> None:
    base_url = os.environ.get("REPOPILOT_PROD_URL", "https://repopilot-mff0.onrender.com").rstrip(
        "/"
    )
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(f"{base_url}/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["worker_running"] is True
