"""Agent runner Lambda entry point (README §5.6).

Holds NO GitHub write credentials and emits only typed ActionProposal objects.
Refuses to run on `blocked` verdicts or incident level >= 1.
"""

from __future__ import annotations

from typing import Any

from agent.graph import RepoPilotAgentGraph
from agent.nodes.workflow_nodes import AgentDependencies
from agent.state import AgentState
from core.models import ActionProposal, Verdict


def run_agent_with_context(
    state: AgentState,
    *,
    verdict: Verdict,
    incident_level: int,
    deps: AgentDependencies,
) -> tuple[list[ActionProposal], list[str]]:
    """Execute the read-only agent workflow and return `(proposals, retrieved_paths)`."""
    if verdict == "blocked":
        # Blocked content must NEVER reach the agent
        return [], []
    if incident_level >= 1:
        # Level 1 (degraded) or higher halts agent inference
        return [], []

    state["mode"] = "restricted" if verdict == "suspicious" else "normal"
    graph = RepoPilotAgentGraph(deps)
    result = graph.invoke(state)
    proposals = list(result.get("proposals") or [])
    retrieved_paths = [h.path for h in (result.get("knowledge_hits") or [])]
    return proposals, retrieved_paths


def run_agent(
    state: AgentState,
    *,
    verdict: Verdict,
    incident_level: int,
    deps: AgentDependencies,
) -> list[ActionProposal]:
    """Execute the read-only agent workflow under strict verdict/incident gating."""
    proposals, _ = run_agent_with_context(
        state,
        verdict=verdict,
        incident_level=incident_level,
        deps=deps,
    )
    return proposals


def lambda_handler(event: dict[str, object], context: object) -> dict[str, object]:
    """AWS Lambda entry point for read-only agent inference (no GitHub write access)."""
    from core.bedrock import BotoBedrockClient
    from core.config import RuntimeSettings
    from core.ddb import BotoDynamoDBStore

    payload: dict[str, Any] = event if isinstance(event, dict) else {}
    verdict = str(payload.get("verdict") or "blocked")
    if verdict not in {"clean", "suspicious", "blocked"}:
        return {"ok": False, "error": "invalid_verdict"}
    incident_level = int(payload.get("incident_level") or 0)
    raw_state = payload.get("state")
    if not isinstance(raw_state, dict):
        return {"ok": False, "error": "missing_state"}

    settings = RuntimeSettings()
    bedrock = (
        BotoBedrockClient(
            model_id=settings.bedrock_model_id,
            embedding_model_id=settings.bedrock_embedding_model_id,
            guardrail_id=settings.bedrock_guardrail_id,
            guardrail_version=settings.bedrock_guardrail_version,
            region_name=settings.aws_region,
        )
        if settings.bedrock_model_id
        else None
    )
    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    # Strongly consistent incident check (P1V-008 + global bypass fix):
    # Always check global incident level; reject missing/malformed repo_id fail-closed.
    from functions.event_processor.handler import get_active_incident_level

    repo_obj = raw_state.get("repo")
    repo_id = (
        str(repo_obj.get("repo_id") or "").strip()
        if isinstance(repo_obj, dict)
        else str(getattr(repo_obj, "repo_id", "")).strip()
    )
    global_level = get_active_incident_level(store, "global")
    incident_level = max(incident_level, global_level)
    if not repo_id:
        return {"ok": False, "error": "missing_repo_id", "incident_level": incident_level}
    active_level = get_active_incident_level(store, repo_id)
    incident_level = max(incident_level, active_level)
    proposals, retrieved_paths = run_agent_with_context(
        raw_state,  # type: ignore[arg-type]
        verdict=verdict,  # type: ignore[arg-type]
        incident_level=incident_level,
        deps=AgentDependencies(bedrock=bedrock, store=store),
    )
    return {
        "ok": True,
        "proposals": [p.model_dump(mode="json") for p in proposals],
        "retrieved_paths": retrieved_paths,
    }
