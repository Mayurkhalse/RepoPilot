"""Agent runtime using LangGraph (with identical local fallback runner).

Keeps LangGraph behind the `AgentRuntime` protocol so alternative runtimes
(e.g., Strands Agents) can be added later without changing callers (TD-003).
"""

from __future__ import annotations

from typing import Any, Protocol

from agent.nodes.workflow_nodes import (
    AgentDependencies,
    build_proposals,
    detect_duplicate,
    draft_reply,
    flag_risks,
    load_context,
    retrieve_knowledge,
    summarise_pr,
    triage_issue,
)
from agent.state import AgentState


class AgentRuntime(Protocol):
    def invoke(self, state: AgentState) -> AgentState: ...


class RepoPilotAgentGraph:
    """Executes the README §12 agent workflow using LangGraph when installed."""

    def __init__(self, deps: AgentDependencies) -> None:
        self._deps = deps
        self._langgraph_app = self._try_build_langgraph()

    def _try_build_langgraph(self) -> Any | None:
        try:
            from langgraph.graph import END, StateGraph  # type: ignore[import-untyped]
        except ImportError:
            return None

        deps = self._deps
        graph = StateGraph(AgentState)
        graph.add_node("load_context", lambda s: load_context(s, deps))
        graph.add_node("triage_issue", lambda s: triage_issue(s, deps))
        graph.add_node("detect_duplicate", lambda s: detect_duplicate(s, deps))
        graph.add_node("retrieve_knowledge", lambda s: retrieve_knowledge(s, deps))
        graph.add_node("draft_reply", lambda s: draft_reply(s, deps))
        graph.add_node("summarise_pr", lambda s: summarise_pr(s, deps))
        graph.add_node("flag_risks", lambda s: flag_risks(s, deps))
        graph.add_node("build_proposals", lambda s: build_proposals(s, deps))

        graph.set_entry_point("load_context")
        graph.add_conditional_edges(
            "load_context",
            lambda s: "issue" if s["item"].item_type == "issue" else "pr",
            {"issue": "triage_issue", "pr": "summarise_pr"},
        )
        graph.add_edge("triage_issue", "detect_duplicate")
        graph.add_edge("detect_duplicate", "retrieve_knowledge")
        graph.add_conditional_edges(
            "retrieve_knowledge",
            lambda s: (
                "reply" if (s.get("mode") == "normal" and s.get("reply_allowed", True)) else "skip"
            ),
            {"reply": "draft_reply", "skip": "build_proposals"},
        )
        graph.add_edge("draft_reply", "build_proposals")
        graph.add_edge("summarise_pr", "flag_risks")
        graph.add_edge("flag_risks", "build_proposals")
        graph.add_edge("build_proposals", END)
        return graph.compile()

    def invoke(self, state: AgentState) -> AgentState:
        if self._langgraph_app is not None:
            result: AgentState = self._langgraph_app.invoke(state)
            return result

        # Identical typed sequential execution when langgraph is not installed locally.
        s = load_context(dict(state), self._deps)  # type: ignore[arg-type]
        if s["item"].item_type == "issue":
            s = triage_issue(s, self._deps)
            s = detect_duplicate(s, self._deps)
            s = retrieve_knowledge(s, self._deps)
            if s.get("mode") == "normal" and s.get("reply_allowed", True):
                s = draft_reply(s, self._deps)
        else:
            s = summarise_pr(s, self._deps)
            s = flag_risks(s, self._deps)
        return build_proposals(s, self._deps)
