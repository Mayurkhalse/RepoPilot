"""Agent runner Lambda entry point (README §5.6).

Holds NO GitHub write credentials and emits only typed ActionProposal objects.
Refuses to run on `blocked` verdicts or incident level >= 1.
"""

from __future__ import annotations

from agent.graph import RepoPilotAgentGraph
from agent.nodes.workflow_nodes import AgentDependencies
from agent.state import AgentState
from core.models import ActionProposal, Verdict


def run_agent(
    state: AgentState,
    *,
    verdict: Verdict,
    incident_level: int,
    deps: AgentDependencies,
) -> list[ActionProposal]:
    """Execute the read-only agent workflow under strict verdict/incident gating."""
    if verdict == "blocked":
        # Blocked content must NEVER reach the agent
        return []
    if incident_level >= 1:
        # Level 1 (degraded) or higher halts agent inference
        return []

    state["mode"] = "restricted" if verdict == "suspicious" else "normal"
    graph = RepoPilotAgentGraph(deps)
    result = graph.invoke(state)
    return list(result.get("proposals") or [])
