"""Event-processing orchestrator connecting all RepoPilot MVP stages (README §5.2).

Enforces:
- Explicit routing by GitHub event_name (never by untrusted contributor text).
- Delivery-level idempotency before executing GitHub writes.
- Incident operating levels (0 normal, 1 degraded, 2 safe mode, 3 halt).
- Input normalisation & guardrails before any agent call.
- Quarantine on `blocked` verdicts (never reaches agent).
- Deterministic PR classification and pure policy evaluation before summaries.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent.nodes.workflow_nodes import AgentDependencies
from agent.state import AgentState
from core.config import Config
from core.ddb import (
    DynamoDBStore,
    item_key,
    persist_installation_binding,
    revoke_installation_binding,
    verification_key,
)
from core.errors import AuthorizationError
from core.github_client import GitHubReadClient, GitHubWriteClient
from core.ids import reset_correlation_id, set_correlation_id
from core.models import (
    ActionProposal,
    ActionResult,
    Decision,
    EventKind,
    Evidence,
    ItemContext,
    PRFacts,
    RepoRef,
    RepoState,
    trust_tier_from_association,
    utc_now,
)
from core.plugin_api import InputGuard, OutputGuard
from core.policy import decide_merge
from core.pr_state import PRLifecycleState, on_new_push
from core.s3 import ObjectStore
from functions.action_executor.handler import execute_proposal
from functions.agent_runner.handler import run_agent, run_agent_with_context
from functions.event_processor.handler import (
    extract_untrusted_fields,
    get_active_incident_level,
    get_active_session_id,
    log_activity,
    normalise_webhook_event,
    persist_verdict,
    upsert_item_state,
)
from functions.session_control.handler import handle_slash_command, parse_slash_command
from plugins.classifiers.rule_based import RuleBasedClassifier
from plugins.guards.pipeline import run_input_guardrails
from plugins.verifiers.ci_status import CIStatusVerifier

_IDEMP_TTL_SECONDS = 7 * 24 * 3600
_PR_SCREEN_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})


def _is_self_bot_login(sender_login: str, bot_login: str) -> bool:
    """Return True only when `sender_login` matches the configured App bot login exactly."""
    sender_norm = (sender_login or "").strip().lower()
    bot_norm = (bot_login or "").strip().lower()
    if not sender_norm or not bot_norm:
        return False
    return sender_norm == bot_norm


@dataclass
class OrchestratorDependencies:
    config: Config
    store: DynamoDBStore
    object_store: ObjectStore
    input_guards: Sequence[InputGuard]
    output_guards: Sequence[OutputGuard]
    agent_deps: AgentDependencies
    gh_read: GitHubReadClient | None = None
    gh_write: GitHubWriteClient | None = None
    notifier: Callable[[str, str], None] | None = None
    classifier: RuleBasedClassifier = field(default_factory=RuleBasedClassifier)
    ci_verifier: CIStatusVerifier = field(default_factory=CIStatusVerifier)
    agent_invoker: (
        Callable[[AgentState, str, int], tuple[list[ActionProposal], list[str]]] | None
    ) = None
    action_invoker: (
        Callable[[ActionProposal, str, str, ItemContext, int, int], ActionResult] | None
    ) = None
    session_invoker: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    gh_read_factory: Callable[[str, int], GitHubReadClient] | None = None
    bot_login: str = ""


@dataclass
class OrchestrationResult:
    handled: bool
    route: str
    delivery_id: str
    verdict: str | None = None
    proposals_count: int = 0
    executed_actions: list[ActionResult] = field(default_factory=list)
    decision: Decision | None = None
    reason: str = ""
    retryable: bool = False


class _SimpleVerifyContext:
    def __init__(self, repo: RepoRef, github_client: GitHubReadClient) -> None:
        self.repo = repo
        self.github_client = github_client


def _claim_action_idempotency(
    store: DynamoDBStore,
    delivery_id: str,
    proposal: ActionProposal,
) -> bool:
    """Atomically claim execution slot for (delivery_id, kind, target)."""
    if not delivery_id:
        return True
    pk = f"IDEMP#{delivery_id}"
    sk = f"{proposal.kind}#{proposal.target}"
    return store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "created_at": int(time.time()),
            "ttl": int(time.time()) + _IDEMP_TTL_SECONDS,
        },
        if_not_exists=True,
    )


def _execute_proposals_idempotently(
    proposals: list[ActionProposal],
    *,
    delivery_id: str,
    repo_full_name: str,
    session_id: str,
    ctx: ItemContext,
    deps: OrchestratorDependencies,
    incident_level: int,
    installation_id: int = 0,
) -> list[ActionResult]:
    results: list[ActionResult] = []
    if deps.gh_write is None and deps.action_invoker is None:
        return results
    for proposal in proposals:
        if not _claim_action_idempotency(deps.store, delivery_id, proposal):
            results.append(
                ActionResult(
                    allowed=False,
                    executed=False,
                    kind=proposal.kind,
                    target=proposal.target,
                    rule="duplicate_action_skipped",
                    reason=f"action already claimed for delivery {delivery_id}",
                )
            )
            continue
        if deps.action_invoker is not None:
            res = deps.action_invoker(
                proposal,
                repo_full_name,
                session_id,
                ctx,
                incident_level,
                installation_id,
            )
        elif deps.gh_write is not None:
            res = execute_proposal(
                proposal,
                repo_full_name=repo_full_name,
                session_id=session_id,
                ctx=ctx,
                config=deps.config,
                output_guards=deps.output_guards,
                store=deps.store,
                gh_write=deps.gh_write,
                incident_level=incident_level,
                notifier=deps.notifier,
            )
        else:
            continue
        results.append(res)
    return results


def _quarantine_item(
    *,
    delivery_id: str,
    repo_id: str,
    repo_full_name: str,
    session_id: str,
    item_type: str,
    number: int,
    target: str,
    reasons: list[str],
    deps: OrchestratorDependencies,
    incident_level: int,
    installation_id: int = 0,
) -> list[ActionResult]:
    log_activity(
        deps.store,
        session_id,
        EventKind.GUARD_BLOCKED,
        item_ref=target,
        summary=f"Quarantined {target} due to blocked input guardrail verdict",
        decision="quarantined",
        reason="; ".join(reasons[:5]),
    )
    proposals = [
        ActionProposal(
            kind="label",
            target=target,
            payload={"labels": ["rp:quarantined"]},
            source="input_guardrails",
        ),
        ActionProposal(
            kind="notify",
            target=target,
            payload={
                "subject": f"RepoPilot quarantined {target}",
                "message": f"Blocked by input guardrails. Reasons: {', '.join(reasons[:5])}",
            },
            source="input_guardrails",
        ),
    ]
    ctx = ItemContext(
        repo_id=repo_id,
        item_type=item_type,  # type: ignore[arg-type]
        number=number,
        verdict="blocked",
        back_on=deps.config.holiday_mode.back_on,
    )
    return _execute_proposals_idempotently(
        proposals,
        delivery_id=delivery_id,
        repo_full_name=repo_full_name,
        session_id=session_id,
        ctx=ctx,
        deps=deps,
        incident_level=incident_level,
        installation_id=installation_id,
    )


def _handle_ci_event(
    envelope: dict[str, Any],
    repo_id: str,
    session_id: str | None,
    deps: OrchestratorDependencies,
) -> OrchestrationResult:
    delivery_id = str(envelope.get("delivery_id") or "")
    event_name = str(envelope.get("event_name") or "")
    payload = envelope.get("payload") or {}
    raw_obj = payload.get(event_name)
    obj: dict[str, Any] = raw_obj if isinstance(raw_obj, dict) else payload
    head_sha = str(obj.get("head_sha") or "")
    conclusion = str(obj.get("conclusion") or "").lower()
    if not head_sha:
        return OrchestrationResult(
            handled=False,
            route="ci_ignored",
            delivery_id=delivery_id,
            reason="missing head_sha on CI event",
        )

    status = "pass" if conclusion == "success" else ("fail" if conclusion else "error")
    prs = obj.get("pull_requests") or []
    recorded = 0
    for pr in prs:
        if not isinstance(pr, dict) or not pr.get("number"):
            continue
        pr_num = int(pr["number"])
        pk, sk = verification_key(repo_id, pr_num, "ci", head_sha)
        deps.store.put_item(
            {
                "PK": pk,
                "SK": sk,
                "status": status,
                "head_sha": head_sha,
                "source": event_name,
                "updated_at": utc_now().isoformat(),
            }
        )
        if session_id:
            log_activity(
                deps.store,
                session_id,
                EventKind.VERIFICATION_FINISHED,
                item_ref=f"pr#{pr_num}",
                summary=f"CI {event_name} finished with status={status} for {head_sha[:8]}",
                decision=status,
            )
        recorded += 1

    return OrchestrationResult(
        handled=recorded > 0,
        route="ci_status",
        delivery_id=delivery_id,
        reason=f"recorded {recorded} CI evidence item(s)",
    )


def _handle_push_event(
    envelope: dict[str, Any],
    repo_id: str,
    session_id: str | None,
    deps: OrchestratorDependencies,
) -> OrchestrationResult:
    delivery_id = str(envelope.get("delivery_id") or "")
    payload = envelope.get("payload") or {}
    pr_number = payload.get("pr_number")
    if pr_number is not None:
        pk, sk = item_key(repo_id, "pr", int(pr_number))
        existing = deps.store.get_item(pk, sk)
        if existing:
            raw_state = str(existing.get("state") or PRLifecycleState.RECEIVED.value)
            try:
                cur_state = PRLifecycleState(raw_state)
            except ValueError:
                cur_state = PRLifecycleState.RECEIVED
            new_state = on_new_push(cur_state)
            existing["state"] = new_state.value
            existing["updated_at"] = utc_now().isoformat()
            deps.store.put_item(existing)
    if session_id:
        log_activity(
            deps.store,
            session_id,
            EventKind.ITEM_OPENED,
            summary=f"Push received on ref {payload.get('ref', 'unknown')}",
        )
    return OrchestrationResult(
        handled=True,
        route="push",
        delivery_id=delivery_id,
        reason="push processed and stale PR states reset if applicable",
    )


def _handle_installation_event(
    envelope: dict[str, Any],
    deps: OrchestratorDependencies,
) -> OrchestrationResult:
    """Persist or revoke `REPO#{repo_id} / META` bindings from GitHub installation events."""
    delivery_id = str(envelope.get("delivery_id") or "")
    event_name = str(envelope.get("event_name") or "")
    payload = envelope.get("payload") or {}
    action = str(payload.get("action") or "").lower()
    inst = payload.get("installation") or {}
    raw_inst_id = inst.get("id")
    if isinstance(raw_inst_id, bool) or raw_inst_id is None:
        return OrchestrationResult(
            handled=False,
            route="installation",
            delivery_id=delivery_id,
            reason="missing or invalid installation.id",
        )
    try:
        installation_id = int(raw_inst_id)
    except (TypeError, ValueError):
        return OrchestrationResult(
            handled=False,
            route="installation",
            delivery_id=delivery_id,
            reason="malformed installation.id",
        )
    if installation_id <= 0:
        return OrchestrationResult(
            handled=False,
            route="installation",
            delivery_id=delivery_id,
            reason="installation.id must be positive",
        )

    event_ts = int(payload.get("event_ts") or 0)
    added_repos: list[Any] = []
    removed_repos: list[Any] = []
    if event_name == "installation":
        if action in {"created", "unsuspend"}:
            added_repos = list(payload.get("repositories") or [])
        elif action in {"deleted", "suspend"}:
            removed_repos = list(payload.get("repositories") or [])
    elif event_name == "installation_repositories":
        added_repos = list(payload.get("repositories_added") or [])
        removed_repos = list(payload.get("repositories_removed") or [])

    bound = 0
    for repo_row in added_repos:
        if not isinstance(repo_row, dict) or not repo_row.get("id"):
            continue
        if persist_installation_binding(
            deps.store,
            repo_id=str(repo_row["id"]),
            full_name=str(repo_row.get("full_name") or ""),
            installation_id=installation_id,
            default_branch=str(repo_row.get("default_branch") or "main"),
            event_ts=event_ts,
        ):
            bound += 1

    revoked = 0
    for repo_row in removed_repos:
        if not isinstance(repo_row, dict) or not repo_row.get("id"):
            continue
        if revoke_installation_binding(
            deps.store,
            repo_id=str(repo_row["id"]),
            installation_id=installation_id,
        ):
            revoked += 1

    return OrchestrationResult(
        handled=True,
        route="installation",
        delivery_id=delivery_id,
        reason=f"{event_name}:{action} bound={bound} revoked={revoked}",
    )


def process_event_envelope(
    envelope: dict[str, Any],
    deps: OrchestratorDependencies,
) -> OrchestrationResult:
    """Route and process a single queued GitHub webhook envelope."""
    if not isinstance(envelope, dict):
        return OrchestrationResult(
            handled=False, route="invalid", delivery_id="", reason="envelope must be a dict"
        )

    delivery_id = str(envelope.get("delivery_id") or "")
    token = set_correlation_id(delivery_id)
    try:
        ev = normalise_webhook_event(envelope)
        if ev.event_name in {"installation", "installation_repositories"}:
            return _handle_installation_event(envelope, deps)

        if not ev.repo.repo_id:
            return OrchestrationResult(
                handled=False,
                route="invalid",
                delivery_id=delivery_id,
                reason="missing repository id",
            )

        # Ignore comments authored by RepoPilot's own bot login to avoid self-screening loops.
        if ev.event_name == "issue_comment" and _is_self_bot_login(ev.sender_login, deps.bot_login):
            return OrchestrationResult(
                handled=False,
                route="self_bot_ignored",
                delivery_id=delivery_id,
                reason=f"ignored self-authored comment from '{ev.sender_login}'",
            )

        # Route 1: Slash command session control (permission checked via GitHub API)
        if (
            ev.event_name == "issue_comment"
            and ev.action == "created"
            and ev.comment_body
            and parse_slash_command(ev.comment_body) is not None
            and ev.item is not None
        ):
            if deps.session_invoker is not None:
                resp = deps.session_invoker(
                    {
                        "repo_id": ev.repo.repo_id,
                        "repo_full_name": ev.repo.full_name,
                        "installation_id": ev.repo.installation_id,
                        "sender_login": ev.sender_login,
                        "comment_body": ev.comment_body,
                        "item_number": ev.item.number,
                        "item_type": ev.item.item_type,
                        "head_sha": ev.item.head_sha,
                        "back_on": deps.config.holiday_mode.back_on,
                        "correlation_id": delivery_id,
                    }
                )
                if not resp.get("ok"):
                    return OrchestrationResult(
                        handled=False,
                        route="session_control_denied",
                        delivery_id=delivery_id,
                        reason=str(resp.get("message") or resp.get("error") or "denied"),
                    )
                return OrchestrationResult(
                    handled=bool(resp.get("handled")),
                    route="session_control",
                    delivery_id=delivery_id,
                    reason=str(resp.get("message") or ""),
                )
            if deps.gh_read is None:
                return OrchestrationResult(
                    handled=False,
                    route="session_control",
                    delivery_id=delivery_id,
                    reason="gh_read client unavailable for permission check (fail closed)",
                )
            try:
                cmd_res = handle_slash_command(
                    repo_id=ev.repo.repo_id,
                    repo_full_name=ev.repo.full_name,
                    sender_login=ev.sender_login,
                    comment_body=ev.comment_body,
                    item_number=ev.item.number,
                    item_type=ev.item.item_type,
                    head_sha=ev.item.head_sha,
                    config=deps.config,
                    store=deps.store,
                    object_store=deps.object_store,
                    gh_read=deps.gh_read,
                )
                return OrchestrationResult(
                    handled=cmd_res.handled,
                    route="session_control",
                    delivery_id=delivery_id,
                    reason=cmd_res.message,
                )
            except AuthorizationError as exc:
                return OrchestrationResult(
                    handled=False,
                    route="session_control_denied",
                    delivery_id=delivery_id,
                    reason=str(exc),
                )

        # Check active incident level (strongly consistent)
        incident_level = get_active_incident_level(deps.store, ev.repo.repo_id)
        if incident_level >= 3:
            return OrchestrationResult(
                handled=False,
                route="halted",
                delivery_id=delivery_id,
                reason="incident level 3 (halt): retaining event in queue",
                retryable=True,
            )

        session_id = get_active_session_id(deps.store, ev.repo.repo_id)

        # Route 2: CI status events
        if ev.event_name in {"check_run", "check_suite", "workflow_run"}:
            return _handle_ci_event(envelope, ev.repo.repo_id, session_id, deps)

        # Route 3: Push events
        if ev.event_name == "push":
            return _handle_push_event(envelope, ev.repo.repo_id, session_id, deps)

        if not session_id:
            return OrchestrationResult(
                handled=False,
                route="inactive_session",
                delivery_id=delivery_id,
                reason="holiday session is inactive",
            )

        if ev.item is None:
            return OrchestrationResult(
                handled=False,
                route="ignored",
                delivery_id=delivery_id,
                reason=f"event '{ev.event_name}' has no issue/PR target",
            )

        # Safe mode (level 2): persist & log only
        if incident_level >= 2:
            upsert_item_state(deps.store, ev, state="RECEIVED")
            log_activity(
                deps.store,
                session_id,
                EventKind.ITEM_OPENED,
                item_ref=ev.item.target,
                actor=ev.sender_login or "github",
                summary=f"Safe mode: logged {ev.event_name}:{ev.action} without processing",
            )
            return OrchestrationResult(
                handled=True,
                route="safe_mode",
                delivery_id=delivery_id,
                reason="incident level 2: logged event only",
            )

        # Explicit pull_request action filter before screening or summarization.
        if ev.event_name == "pull_request" and ev.item.item_type == "pr":
            if ev.action == "closed":
                payload_pr = (envelope.get("payload") or {}).get("pull_request") or {}
                closed_state = "MERGED" if payload_pr.get("merged") else "CLOSED"
                upsert_item_state(deps.store, ev, state=closed_state)
                return OrchestrationResult(
                    handled=True,
                    route="pull_request_closed",
                    delivery_id=delivery_id,
                    reason=f"recorded PR state={closed_state} without re-screening",
                )
            if ev.action == "converted_to_draft":
                upsert_item_state(deps.store, ev, state="RECEIVED")
                return OrchestrationResult(
                    handled=True,
                    route="pull_request_draft",
                    delivery_id=delivery_id,
                    reason="recorded PR converted_to_draft without re-screening",
                )
            if ev.action not in _PR_SCREEN_ACTIONS and ev.action != "edited":
                return OrchestrationResult(
                    handled=False,
                    route="pull_request_ignored",
                    delivery_id=delivery_id,
                    reason=f"pull_request action '{ev.action}' does not require screening",
                )

        # Route 4 & 5: Issue / ordinary comment / PR -> normalise + input guardrails
        fields = extract_untrusted_fields(
            ev, max_field_chars=deps.config.guardrails.input.max_field_chars
        )
        tier = trust_tier_from_association(ev.sender_association)
        verdict = run_input_guardrails(
            fields,
            tier=tier,
            guards=deps.input_guards,
            config=deps.config,
        )
        persist_verdict(
            deps.store,
            ev.repo.repo_id,
            ev.item.item_type,
            ev.item.number,
            verdict,
            head_sha=ev.item.head_sha,
        )
        log_activity(
            deps.store,
            session_id,
            EventKind.GUARD_SCREENED,
            item_ref=ev.item.target,
            actor=ev.sender_login or "github",
            summary=f"Screened {ev.item.target} with verdict={verdict.verdict}",
            decision=verdict.verdict,
        )

        if verdict.verdict == "blocked":
            upsert_item_state(deps.store, ev, state="QUARANTINED", verdict="blocked")
            executed = _quarantine_item(
                delivery_id=delivery_id,
                repo_id=ev.repo.repo_id,
                repo_full_name=ev.repo.full_name,
                session_id=session_id,
                item_type=ev.item.item_type,
                number=ev.item.number,
                target=ev.item.target,
                reasons=verdict.reasons,
                deps=deps,
                incident_level=incident_level,
                installation_id=ev.repo.installation_id,
            )
            return OrchestrationResult(
                handled=True,
                route="quarantined",
                delivery_id=delivery_id,
                verdict="blocked",
                proposals_count=len(executed),
                executed_actions=executed,
                reason="blocked by input guardrails",
            )

        # PR edits are screened (and quarantined if blocked) but never re-classified or summarized.
        if ev.event_name == "pull_request" and ev.item.item_type == "pr" and ev.action == "edited":
            return OrchestrationResult(
                handled=True,
                route="pull_request_edited",
                delivery_id=delivery_id,
                verdict=verdict.verdict,
                reason="screened edited PR fields without re-summarizing",
            )

        # Route 4: Issues & ordinary issue comments
        if ev.event_name in {"issues", "issue_comment"} and ev.item.item_type == "issue":
            upsert_item_state(deps.store, ev, state="SCREENED", verdict=verdict.verdict)
            state: AgentState = {
                "repo": ev.repo,
                "item": ev.item,
                "screened_text": {k: v.text for k, v in fields.items()},
                "back_on": deps.config.holiday_mode.back_on,
                "reply_allowed": deps.config.agent.reply_to_issues,
                "duplicate_threshold": deps.config.agent.duplicate_threshold,
            }
            if deps.agent_invoker is not None:
                proposals, retrieved_paths = deps.agent_invoker(
                    state, verdict.verdict, incident_level
                )
            else:
                proposals, retrieved_paths = run_agent_with_context(
                    state,
                    verdict=verdict.verdict,
                    incident_level=incident_level,
                    deps=deps.agent_deps,
                )
            fallback_text = deps.config.agent.fallback_reply.format(
                back_on=deps.config.holiday_mode.back_on
            )
            is_fallback = (
                not retrieved_paths
                and len(proposals) == 1
                and proposals[0].kind == "comment"
                and str(proposals[0].payload.get("body") or "").strip() == fallback_text.strip()
            )
            ctx = ItemContext(
                repo_id=ev.repo.repo_id,
                item_type="issue",
                number=ev.item.number,
                verdict=verdict.verdict,
                has_cited_source=bool(retrieved_paths),
                retrieved_paths=retrieved_paths,
                fallback_reply=fallback_text,
                is_fallback_reply=is_fallback,
                back_on=deps.config.holiday_mode.back_on,
            )
            executed = _execute_proposals_idempotently(
                proposals,
                delivery_id=delivery_id,
                repo_full_name=ev.repo.full_name,
                session_id=session_id,
                ctx=ctx,
                deps=deps,
                incident_level=incident_level,
                installation_id=ev.repo.installation_id,
            )
            return OrchestrationResult(
                handled=True,
                route="issue_triage",
                delivery_id=delivery_id,
                verdict=verdict.verdict,
                proposals_count=len(proposals),
                executed_actions=executed,
            )

        # Route 5: Pull requests -> deterministic classifier + policy + summary
        if ev.event_name == "pull_request" and ev.item.item_type == "pr":
            gh_read = deps.gh_read
            owns_gh_read = False
            if gh_read is None and deps.gh_read_factory is not None:
                try:
                    gh_read = deps.gh_read_factory(ev.repo.repo_id, ev.repo.installation_id)
                    owns_gh_read = True
                except AuthorizationError as exc:
                    return OrchestrationResult(
                        handled=False,
                        route="pull_request_denied",
                        delivery_id=delivery_id,
                        verdict=verdict.verdict,
                        reason=str(exc),
                    )
            if gh_read is None:
                return OrchestrationResult(
                    handled=False,
                    route="pull_request",
                    delivery_id=delivery_id,
                    verdict=verdict.verdict,
                    reason="gh_read unavailable for PR file metadata (fail closed)",
                )
            try:
                files = gh_read.get_pr_files(ev.repo.full_name, ev.item.number)
                payload_pr = (envelope.get("payload") or {}).get("pull_request") or {}
                base_sha = str((payload_pr.get("base") or {}).get("sha") or "")
                head_sha = str(ev.item.head_sha or "")
                facts = PRFacts(
                    number=ev.item.number,
                    base_sha=base_sha,
                    head_sha=head_sha,
                    files=files,
                    additions=sum(f.additions for f in files),
                    deletions=sum(f.deletions for f in files),
                    trust_tier=tier,
                    guard_verdict=verdict.verdict,
                )
                cls = deps.classifier.classify(facts, deps.config)
                evidence: list[Evidence] = []
                if head_sha:
                    ci_ev = deps.ci_verifier.verify(facts, _SimpleVerifyContext(ev.repo, gh_read))
                    evidence.append(ci_ev)
            finally:
                if owns_gh_read:
                    close_fn = getattr(gh_read, "close", None)
                    if callable(close_fn):
                        close_fn()
            decision = decide_merge(
                facts,
                cls,
                evidence,
                deps.config,
                RepoState(
                    incident_level=incident_level,
                    session_active=True,
                ),
            )
            upsert_item_state(deps.store, ev, state="CLASSIFIED", verdict=verdict.verdict)
            log_activity(
                deps.store,
                session_id,
                EventKind.CLASSIFIED,
                item_ref=ev.item.target,
                summary=f"PR classified as {cls.type} ({cls.size_tier}, risk={cls.risk_level})",
                decision="allow" if decision.allowed else "deny",
                reason=decision.reason,
            )

            pr_state: AgentState = {
                "repo": ev.repo,
                "item": ev.item,
                "screened_text": {k: v.text for k, v in fields.items()},
                "facts": facts,
                "classification": cls,
                "back_on": deps.config.holiday_mode.back_on,
            }
            if deps.agent_invoker is not None:
                proposals, _ = deps.agent_invoker(pr_state, verdict.verdict, incident_level)
            else:
                proposals = run_agent(
                    pr_state,
                    verdict=verdict.verdict,
                    incident_level=incident_level,
                    deps=deps.agent_deps,
                )
            ctx = ItemContext(
                repo_id=ev.repo.repo_id,
                item_type="pr",
                number=ev.item.number,
                verdict=verdict.verdict,
                has_policy_decision=True,
                policy_allowed=decision.allowed,
                head_sha=head_sha or None,
                evidence=evidence,
                back_on=deps.config.holiday_mode.back_on,
            )
            executed = _execute_proposals_idempotently(
                proposals,
                delivery_id=delivery_id,
                repo_full_name=ev.repo.full_name,
                session_id=session_id,
                ctx=ctx,
                deps=deps,
                incident_level=incident_level,
                installation_id=ev.repo.installation_id,
            )
            return OrchestrationResult(
                handled=True,
                route="pull_request",
                delivery_id=delivery_id,
                verdict=verdict.verdict,
                proposals_count=len(proposals),
                executed_actions=executed,
                decision=decision,
                reason=decision.reason,
            )

        return OrchestrationResult(
            handled=False,
            route="ignored",
            delivery_id=delivery_id,
            reason=f"unsupported event route: {ev.event_name}",
        )
    finally:
        reset_correlation_id(token)
