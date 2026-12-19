"""Modular agent workflow nodes matching README §12.

Nodes:
- load_context
- triage_issue
- detect_duplicate
- retrieve_knowledge
- draft_reply
- summarise_pr
- flag_risks
- build_proposals
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.prompts import (
    DRAFT_REPLY_SYSTEM,
    DUPLICATE_CONFIRM_SYSTEM,
    FLAG_RISKS_SYSTEM,
    PROMPT_VERSION,
    SUMMARISE_PR_SYSTEM,
    TRIAGE_ISSUE_SYSTEM,
    wrap_untrusted,
)
from agent.state import AgentState
from agent.tools import propose_comment, propose_label, propose_notify
from core.bedrock import (
    BedrockClient,
    cosine_similarity,
    pack_float32_vector,
    text_sha256,
    unpack_float32_vector,
)
from core.ddb import DynamoDBStore, embedding_key
from core.models import DuplicateCandidate, KnowledgeHit
from core.plugin_api import KnowledgeProvider

_ALLOWED_ISSUE_LABELS = frozenset(
    {"bug", "enhancement", "question", "documentation", "needs-repro", "good-first-issue"}
)


@dataclass
class AgentDependencies:
    bedrock: BedrockClient | None = None
    store: DynamoDBStore | None = None
    knowledge: KnowledgeProvider | None = None
    fallback_reply: str = "A maintainer will look at this after {back_on}."


def _issue_text(state: AgentState) -> str:
    screened = state.get("screened_text") or {}
    parts: list[str] = []
    if screened.get("title"):
        parts.append(wrap_untrusted("title", screened["title"]))
    if screened.get("body"):
        parts.append(wrap_untrusted("body", screened["body"]))
    return "\n\n".join(parts)


def load_context(state: AgentState, deps: AgentDependencies) -> AgentState:
    state.setdefault("prompt_version", PROMPT_VERSION)
    state.setdefault("knowledge_hits", [])
    state.setdefault("duplicate_candidates", [])
    state.setdefault("suggested_labels", [])
    state.setdefault("risk_flags", [])
    state.setdefault("proposals", [])
    state.setdefault("draft_reply", None)
    state.setdefault("summary", None)
    state.setdefault("error", None)
    return state


def triage_issue(state: AgentState, deps: AgentDependencies) -> AgentState:
    if deps.bedrock is None:
        state["summary"] = "Issue received (LLM backend not configured)."
        return state
    try:
        resp = deps.bedrock.invoke_json(TRIAGE_ISSUE_SYSTEM, _issue_text(state))
        summary = str(resp.get("summary") or "").strip()
        raw_labels = resp.get("labels") or []
        labels = [
            str(lbl).lower().strip()
            for lbl in raw_labels
            if str(lbl).lower().strip() in _ALLOWED_ISSUE_LABELS
        ]
        state["summary"] = summary or "Issue triaged."
        state["suggested_labels"] = labels
    except Exception as exc:  # noqa: BLE001 - fail closed, drop unparseable output
        state["error"] = f"triage_issue:{type(exc).__name__}"
        state["suggested_labels"] = []
    return state


def detect_duplicate(state: AgentState, deps: AgentDependencies) -> AgentState:
    """Detect duplicate issues via binary float32 embeddings and cosine similarity.

    Never automatically closes issues; only records candidates for label/comment proposals.
    """
    if deps.bedrock is None or deps.store is None:
        return state
    repo = state["repo"]
    item = state["item"]
    screened = state.get("screened_text") or {}
    plain_text = f"{screened.get('title', '')}\n{screened.get('body', '')}".strip()
    if not plain_text:
        return state

    threshold = float(state.get("duplicate_threshold", 0.88))
    canonical_text = " ".join(plain_text.split())
    digest = text_sha256(canonical_text)
    expected_model_id = str(deps.bedrock.embedding_model_id or "").strip()

    try:
        # Reuse cached embedding ONLY when model_id AND text_hash match exactly
        pk, sk = embedding_key(repo.repo_id, item.number)
        cached_row = deps.store.get_item(pk, sk)
        current_vec: list[float] | None = None
        reused_cache = False
        if (
            cached_row
            and expected_model_id
            and cached_row.get("model_id") == expected_model_id
            and cached_row.get("text_hash") == digest
            and cached_row.get("vector")
        ):
            try:
                current_vec = unpack_float32_vector(bytes(cached_row["vector"]))
                reused_cache = True
            except (TypeError, ValueError):
                current_vec = None

        if current_vec is None:
            current_vec = deps.bedrock.embed(canonical_text)

        existing = deps.store.query_prefix(f"REPO#{repo.repo_id}", "EMB#ISSUE#")
        candidates: list[DuplicateCandidate] = []
        for row in existing:
            try:
                other_num = int(row.get("issue_number", 0))
            except (TypeError, ValueError):
                continue
            if other_num == item.number or other_num <= 0:
                continue
            # Reject rows missing metadata or produced by a different embedding model
            row_model = str(row.get("model_id") or "").strip()
            row_hash = str(row.get("text_hash") or "").strip()
            if not row_model or not row_hash or row_model != expected_model_id:
                continue
            if not row.get("vector"):
                continue
            try:
                other_vec = unpack_float32_vector(bytes(row["vector"]))
            except (TypeError, ValueError):
                continue
            if len(other_vec) != len(current_vec):
                continue
            sim = cosine_similarity(current_vec, other_vec)
            if sim >= threshold:
                candidates.append(
                    DuplicateCandidate(
                        number=other_num,
                        title=str(row.get("title", "")),
                        similarity=round(sim, 4),
                    )
                )
        candidates.sort(key=lambda c: c.similarity, reverse=True)

        # Optional LLM confirmation on top candidate
        if candidates:
            top = candidates[0]
            prompt = (
                f"New issue:\n{_issue_text(state)}\n\n"
                f"Candidate #{top.number}:\n{wrap_untrusted('candidate_title', top.title)}"
            )
            confirm = deps.bedrock.invoke_json(DUPLICATE_CONFIRM_SYSTEM, prompt)
            if (
                confirm.get("is_duplicate")
                and int(confirm.get("candidate_number") or 0) == top.number
            ):
                top.confirmed = True
                top.reason = str(confirm.get("reason") or "Confirmed similar issue")

        state["duplicate_candidates"] = candidates

        # Persist embedding with model_id and text_hash when freshly computed
        if not reused_cache:
            deps.store.put_item(
                {
                    "PK": pk,
                    "SK": sk,
                    "issue_number": item.number,
                    "title": screened.get("title", ""),
                    "vector": pack_float32_vector(current_vec),
                    "text_hash": digest,
                    "model_id": expected_model_id,
                }
            )
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"detect_duplicate:{type(exc).__name__}"
    return state


def retrieve_knowledge(state: AgentState, deps: AgentDependencies) -> AgentState:
    if deps.knowledge is None:
        return state
    screened = state.get("screened_text") or {}
    query = f"{screened.get('title', '')} {screened.get('body', '')}".strip()
    if not query:
        return state
    try:
        hits: list[KnowledgeHit] = deps.knowledge.retrieve(query, k=3)
        state["knowledge_hits"] = [h for h in hits if h.score > 0.0]
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"retrieve_knowledge:{type(exc).__name__}"
        state["knowledge_hits"] = []
    return state


def draft_reply(state: AgentState, deps: AgentDependencies) -> AgentState:
    """Draft a grounded reply only when knowledge hits exist and mode is normal."""
    if state.get("mode") != "normal" or not state.get("reply_allowed", True):
        state["draft_reply"] = None
        return state

    back_on = state.get("back_on") or "the maintainer returns"
    hits = state.get("knowledge_hits") or []
    if not hits:
        state["draft_reply"] = deps.fallback_reply.format(back_on=back_on)
        return state

    if deps.bedrock is None:
        state["draft_reply"] = deps.fallback_reply.format(back_on=back_on)
        return state

    context_blocks = [f"Source ({h.path}): {h.excerpt}" for h in hits]
    user_prompt = (
        f"Issue:\n{_issue_text(state)}\n\n"
        f"Repository documentation excerpts:\n" + "\n\n".join(context_blocks)
    )
    try:
        resp = deps.bedrock.invoke_json(DRAFT_REPLY_SYSTEM, user_prompt)
        reply = str(resp.get("reply") or "").strip()
        cited = [str(p) for p in (resp.get("cited_paths") or [])]
        valid_paths = {h.path for h in hits}
        if not reply or not any(p in valid_paths for p in cited):
            state["draft_reply"] = deps.fallback_reply.format(back_on=back_on)
        else:
            state["draft_reply"] = reply
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"draft_reply:{type(exc).__name__}"
        state["draft_reply"] = deps.fallback_reply.format(back_on=back_on)
    return state


def summarise_pr(state: AgentState, deps: AgentDependencies) -> AgentState:
    cls = state.get("classification")
    facts = state.get("facts")
    if deps.bedrock is None:
        if cls and facts:
            state["summary"] = (
                f"Classified as `{cls.type}` ({cls.size_tier}, risk={cls.risk_level}) "
                f"across {len(facts.files)} file(s)."
            )
        return state

    screened = state.get("screened_text") or {}
    prompt = (
        f"Classification: {cls.model_dump_json() if cls else 'unknown'}\n\n"
        f"{wrap_untrusted('pr_title', screened.get('title', ''))}\n"
        f"{wrap_untrusted('pr_body', screened.get('body', ''))}"
    )
    try:
        resp = deps.bedrock.invoke_json(SUMMARISE_PR_SYSTEM, prompt)
        state["summary"] = str(resp.get("summary") or "").strip() or None
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"summarise_pr:{type(exc).__name__}"
    return state


def flag_risks(state: AgentState, deps: AgentDependencies) -> AgentState:
    flags: list[str] = list(state.get("risk_flags") or [])
    cls = state.get("classification")
    if cls:
        for path in cls.protected_paths_touched:
            flag = f"Touches protected path: {path}"
            if flag not in flags:
                flags.append(flag)
        if cls.risk_level == "high" and "High risk classification" not in flags:
            flags.append("High risk classification")

    if deps.bedrock is not None:
        screened = state.get("screened_text") or {}
        prompt = (
            f"Classification: {cls.model_dump_json() if cls else 'unknown'}\n\n"
            f"{wrap_untrusted('pr_title', screened.get('title', ''))}\n"
            f"{wrap_untrusted('pr_body', screened.get('body', ''))}"
        )
        try:
            resp: dict[str, Any] = deps.bedrock.invoke_json(FLAG_RISKS_SYSTEM, prompt)
            for item_flag in resp.get("risk_flags") or []:
                text_flag = str(item_flag).strip()
                if text_flag and text_flag not in flags:
                    flags.append(text_flag)
        except Exception as exc:  # noqa: BLE001
            state["error"] = f"flag_risks:{type(exc).__name__}"

    state["risk_flags"] = flags
    return state


def build_proposals(state: AgentState, deps: AgentDependencies) -> AgentState:
    """Deterministic proposal builder enforcing restricted mode."""
    item = state["item"]
    target = item.target
    mode = state.get("mode", "normal")
    pv = state.get("prompt_version", PROMPT_VERSION)
    proposals = list(state.get("proposals") or [])

    labels = list(state.get("suggested_labels") or [])
    confirmed_dups = [c for c in (state.get("duplicate_candidates") or []) if c.confirmed]
    if confirmed_dups and "rp:possible-duplicate" not in labels:
        labels.append("rp:possible-duplicate")

    if labels:
        proposals.append(propose_label(target, labels, source="build_proposals", prompt_version=pv))

    if item.item_type == "issue":
        # Restricted mode (suspicious content) emits NO comment replies
        if mode == "normal" and state.get("draft_reply"):
            cited = [h.path for h in (state.get("knowledge_hits") or [])]
            body = str(state["draft_reply"])
            if confirmed_dups:
                dup_refs = ", ".join(f"#{c.number}" for c in confirmed_dups[:3])
                body = f"{body}\n\nPossible duplicate(s): {dup_refs}."
            proposals.append(
                propose_comment(
                    target,
                    body,
                    source="draft_reply",
                    prompt_version=pv,
                    cited_paths=cited,
                )
            )
        elif mode == "restricted":
            proposals.append(
                propose_notify(
                    target,
                    f"Suspicious issue {target} held in restricted mode",
                    state.get("summary") or "Suspicious content detected.",
                    source="build_proposals",
                )
            )
    else:
        summary = state.get("summary")
        flags = state.get("risk_flags") or []
        if summary or flags:
            lines = [summary or f"Summary for {target}."]
            if flags:
                lines.append("\n**Risk flags:**")
                for flag in flags:
                    lines.append(f"- {flag}")
            proposals.append(
                propose_comment(
                    target,
                    "\n".join(lines),
                    source="summarise_pr",
                    prompt_version=pv,
                )
            )

    state["proposals"] = proposals
    return state
