"""Event normalisation and pipeline controller Lambda (README §5.2)."""

from __future__ import annotations

from typing import Any

from core.ddb import (
    DynamoDBStore,
    active_incident_key,
    active_session_key,
    activity_key,
    item_key,
    verdict_key,
)
from core.ids import get_correlation_id, new_ulid
from core.models import (
    CombinedGuardVerdict,
    EventKind,
    ItemRef,
    NormalizedWebhookEvent,
    RepoRef,
    trust_tier_from_association,
    utc_now,
)
from core.normalise import normalise_text


def normalise_webhook_event(envelope: dict[str, Any]) -> NormalizedWebhookEvent:
    """Convert a queued GitHub webhook envelope into a typed NormalizedWebhookEvent."""
    delivery_id = str(envelope.get("delivery_id", ""))
    event_name = str(envelope.get("event_name", ""))
    payload = envelope.get("payload") or {}
    action = str(payload.get("action") or "")

    repo_raw = payload.get("repository") or {}
    inst_raw = payload.get("installation") or {}
    repo = RepoRef(
        repo_id=str(repo_raw.get("id", "")),
        full_name=str(repo_raw.get("full_name", "")),
        installation_id=int(inst_raw.get("id") or 0),
        default_branch=str(repo_raw.get("default_branch") or "main"),
    )

    sender = payload.get("sender") or {}
    sender_login = str(sender.get("login") or "")

    item: ItemRef | None = None
    title: str | None = None
    body: str | None = None
    comment_body: str | None = None
    branch_name: str | None = None
    sender_assoc = "NONE"

    if "pull_request" in payload and isinstance(payload["pull_request"], dict):
        pr = payload["pull_request"]
        pr_author_login = str((pr.get("user") or {}).get("login") or "")
        pr_author_assoc = str(pr.get("author_association") or "NONE")
        # Never inherit PR author trust for a different or unverified actor (e.g. editor).
        if sender_login and pr_author_login and sender_login.lower() == pr_author_login.lower():
            sender_assoc = pr_author_assoc
        else:
            sender_assoc = "NONE"
        head = pr.get("head") or {}
        branch_name = str(head.get("ref") or "")
        title = str(pr.get("title") or "")
        body = str(pr.get("body") or "")
        item = ItemRef(
            repo_id=repo.repo_id,
            item_type="pr",
            number=int(pr.get("number") or 0),
            head_sha=head.get("sha"),
            author_login=pr_author_login,
            author_association=pr_author_assoc,
        )
    elif "issue" in payload and isinstance(payload["issue"], dict):
        issue = payload["issue"]
        item_type = "pr" if "pull_request" in issue else "issue"
        issue_author_login = str((issue.get("user") or {}).get("login") or "")
        issue_author_assoc = str(issue.get("author_association") or "NONE")
        if (
            sender_login
            and issue_author_login
            and sender_login.lower() == issue_author_login.lower()
        ):
            sender_assoc = issue_author_assoc
        else:
            sender_assoc = "NONE"
        title = str(issue.get("title") or "")
        body = str(issue.get("body") or "")
        item = ItemRef(
            repo_id=repo.repo_id,
            item_type=item_type,  # type: ignore[arg-type]
            number=int(issue.get("number") or 0),
            author_login=issue_author_login,
            author_association=issue_author_assoc,
        )

    if "comment" in payload and isinstance(payload["comment"], dict):
        comment = payload["comment"]
        comment_body = str(comment.get("body") or "")
        comment_author_login = str((comment.get("user") or {}).get("login") or "")
        # Never inherit issue/PR author association, and fail closed on mismatched comment actor.
        if (
            comment_author_login
            and sender_login
            and comment_author_login.lower() != sender_login.lower()
        ):
            sender_assoc = "NONE"
        else:
            sender_assoc = str(comment.get("author_association") or "NONE")

    commit_messages: list[str] = []
    for commit in payload.get("commits") or []:
        if isinstance(commit, dict) and commit.get("message"):
            commit_messages.append(str(commit["message"]))

    return NormalizedWebhookEvent(
        delivery_id=delivery_id,
        event_name=event_name,
        action=action,
        repo=repo,
        item=item,
        sender_login=sender_login,
        sender_association=sender_assoc,
        comment_body=comment_body,
        title=title,
        body=body,
        branch_name=branch_name,
        commit_messages=commit_messages,
    )


def _parse_incident_level(record: dict[str, Any] | None) -> int:
    """Parse an INCIDENT#ACTIVE record, failing closed to safe mode (2) if malformed."""
    if not record:
        return 0
    raw = record.get("level")
    if raw is None:
        return 2
    try:
        level = int(raw)
    except (TypeError, ValueError):
        return 2
    if level < 0 or level > 3:
        return 2
    return level


def get_active_incident_level(store: DynamoDBStore, repo_id: str) -> int:
    """Strongly consistent read of `max(repo_level, global_level)` incident state."""
    pk, sk = active_incident_key(repo_id)
    repo_level = _parse_incident_level(store.get_item(pk, sk, consistent_read=True))
    if repo_id == "global":
        return repo_level
    g_pk, g_sk = active_incident_key("global")
    global_level = _parse_incident_level(store.get_item(g_pk, g_sk, consistent_read=True))
    return max(repo_level, global_level)


def log_activity(
    store: DynamoDBStore,
    session_id: str,
    kind: EventKind,
    *,
    item_ref: str = "",
    actor: str = "repopilot",
    summary: str,
    decision: str = "",
    reason: str = "",
) -> str:
    event_id = new_ulid()
    pk, sk = activity_key(session_id, event_id)
    store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "event_id": event_id,
            "session_id": session_id,
            "kind": kind.value,
            "item_ref": item_ref,
            "actor": actor,
            "summary": summary,
            "decision": decision,
            "reason": reason,
            "correlation_id": get_correlation_id(),
            "created_at": utc_now().isoformat(),
        }
    )
    return event_id


def persist_verdict(
    store: DynamoDBStore,
    repo_id: str,
    item_type: str,
    number: int,
    verdict: CombinedGuardVerdict,
    *,
    head_sha: str | None = None,
) -> str:
    verdict_id = new_ulid()
    pk, sk = verdict_key(repo_id, item_type, number, verdict_id)
    store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "verdict_id": verdict_id,
            "verdict": verdict.verdict,
            "score": str(verdict.score),
            "trust_tier": verdict.trust_tier,
            "head_sha": (head_sha or "").strip(),
            "fields_screened": verdict.fields_screened,
            "reasons": verdict.reasons,
            "layers": [r.model_dump(mode="json") for r in verdict.layer_results],
            "created_at": verdict.created_at.isoformat(),
        }
    )
    return verdict_id


def extract_untrusted_fields(
    ev: NormalizedWebhookEvent,
    *,
    max_field_chars: int = 20000,
) -> dict[str, Any]:
    """Normalise every attacker-controlled field present on a webhook event."""
    fields: dict[str, Any] = {}
    if ev.title is not None:
        fields["title"] = normalise_text("title", ev.title, max_chars=max_field_chars)
    if ev.body is not None:
        fields["body"] = normalise_text("body", ev.body, max_chars=max_field_chars)
    if ev.comment_body is not None:
        fields["comment"] = normalise_text("comment", ev.comment_body, max_chars=max_field_chars)
    if ev.branch_name is not None:
        fields["branch_name"] = normalise_text(
            "branch_name", ev.branch_name, max_chars=min(512, max_field_chars)
        )
    if ev.commit_messages:
        joined = "\n".join(ev.commit_messages)
        fields["commit_messages"] = normalise_text(
            "commit_messages", joined, max_chars=max_field_chars
        )
    if ev.diff_lines:
        joined_diff = "\n".join(ev.diff_lines)
        fields["diff"] = normalise_text("diff", joined_diff, max_chars=max_field_chars)
    return fields


def upsert_item_state(
    store: DynamoDBStore,
    ev: NormalizedWebhookEvent,
    *,
    state: str,
    verdict: str = "clean",
) -> None:
    """Persist or update the issue/PR state record in DynamoDB."""
    if ev.item is None:
        return
    pk, sk = item_key(ev.repo.repo_id, ev.item.item_type, ev.item.number)
    now_iso = utc_now().isoformat()
    tier = trust_tier_from_association(ev.sender_association)
    store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "repo_id": ev.repo.repo_id,
            "item_type": ev.item.item_type,
            "number": ev.item.number,
            "state": state,
            "trust_tier": tier,
            "verdict": verdict,
            "head_sha": ev.item.head_sha or "",
            "updated_at": now_iso,
            "GSI1PK": f"REPO#{ev.repo.repo_id}#STATE#{state}",
            "GSI1SK": now_iso,
        }
    )


def get_active_session_id(store: DynamoDBStore, repo_id: str) -> str | None:
    pk, sk = active_session_key(repo_id)
    rec = store.get_item(pk, sk, consistent_read=True)
    return str(rec["session_id"]) if rec else None


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entry point for SQS FIFO event batches with partial batch failures."""
    import json

    from agent.nodes.workflow_nodes import AgentDependencies
    from core.config import Config, HolidayModeConfig, RuntimeSettings
    from core.ddb import BotoDynamoDBStore, verify_repo_installation_binding
    from core.errors import ExternalServiceError
    from core.github_client import GitHubRESTClient, mint_installation_token
    from core.ids import get_correlation_id, reset_correlation_id, set_correlation_id
    from core.lambda_invoke import invoke_json_lambda
    from core.logging import get_logger, log_event
    from core.models import ActionProposal, ActionResult, ItemContext
    from core.s3 import BotoS3Store
    from core.secrets import get_secret_string
    from functions.event_processor.orchestrator import (
        OrchestratorDependencies,
        process_event_envelope,
    )
    from plugins.guards.heuristics import HeuristicsGuard
    from plugins.guards.ml_classifier import MLClassifierGuard
    from plugins.output_guards.action_validator import ActionValidatorGuard
    from plugins.output_guards.comment_filter import CommentFilterGuard

    logger = get_logger(__name__)
    settings = RuntimeSettings()
    store = BotoDynamoDBStore(
        settings.ddb_table_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    object_store = BotoS3Store(
        settings.s3_bucket_name,
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    # Least-privilege boundary (P1V-005): EventProcessorFn holds NO Bedrock or
    # GitHub write credentials; it delegates strictly over least-privilege Lambda invokes.
    config = Config(holiday_mode=HolidayModeConfig(back_on="TBD"))

    def _serialize_state(state: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in dict(state).items():
            if hasattr(value, "model_dump"):
                out[key] = value.model_dump(mode="json")
            elif isinstance(value, list):
                out[key] = [
                    item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                    for item in value
                ]
            else:
                out[key] = value
        return out

    def _make_agent_invoker(fn_name: str) -> Any:
        def _invoke(
            state: Any, verdict: str, incident_level: int
        ) -> tuple[list[ActionProposal], list[str]]:
            resp = invoke_json_lambda(
                fn_name,
                {
                    "verdict": verdict,
                    "incident_level": incident_level,
                    "state": _serialize_state(state),
                    "correlation_id": get_correlation_id(),
                },
                region_name=settings.aws_region,
                endpoint_url=settings.aws_endpoint_url,
            )
            if not resp.get("ok"):
                raise ExternalServiceError(
                    f"AgentRunnerFn returned error: {resp.get('error') or 'unknown'}"
                )
            raw_proposals = resp.get("proposals")
            if not isinstance(raw_proposals, list):
                raise ExternalServiceError("AgentRunnerFn response missing proposals list")
            proposals = [ActionProposal.model_validate(p) for p in raw_proposals]
            raw_paths = resp.get("retrieved_paths") or []
            retrieved_paths = [str(p) for p in raw_paths] if isinstance(raw_paths, list) else []
            return proposals, retrieved_paths

        return _invoke

    def _make_action_invoker(fn_name: str) -> Any:
        def _invoke(
            proposal: ActionProposal,
            repo_full_name: str,
            session_id: str,
            ctx: ItemContext,
            incident_level: int,
            installation_id: int,
        ) -> ActionResult:
            resp = invoke_json_lambda(
                fn_name,
                {
                    "proposal": proposal.model_dump(mode="json"),
                    "ctx": ctx.model_dump(mode="json"),
                    "repo_full_name": repo_full_name,
                    "session_id": session_id,
                    "installation_id": installation_id,
                    "incident_level": incident_level,
                    "correlation_id": get_correlation_id(),
                },
                region_name=settings.aws_region,
                endpoint_url=settings.aws_endpoint_url,
            )
            if resp.get("ok") is False:
                return ActionResult(
                    allowed=False,
                    executed=False,
                    kind=proposal.kind,
                    target=proposal.target,
                    rule=str(resp.get("error") or "lambda_rejected"),
                    reason=str(resp.get("message") or resp.get("error") or "action rejected"),
                )
            return ActionResult.model_validate(resp)

        return _invoke

    def _make_session_invoker(fn_name: str) -> Any:
        def _invoke(payload: dict[str, Any]) -> dict[str, Any]:
            return invoke_json_lambda(
                fn_name,
                payload,
                region_name=settings.aws_region,
                endpoint_url=settings.aws_endpoint_url,
            )

        return _invoke

    def _make_gh_read_factory() -> Any:
        def _factory(repo_id: str, installation_id: int) -> GitHubRESTClient:
            verify_repo_installation_binding(store, repo_id, installation_id)
            private_key_pem = get_secret_string(
                settings.github_app_key_secret_name,
                region_name=settings.aws_region,
                endpoint_url=settings.aws_endpoint_url,
            )
            token = mint_installation_token(
                settings.github_app_id,
                private_key_pem,
                installation_id,
                permissions={
                    "metadata": "read",
                    "pull_requests": "read",
                    "checks": "read",
                    "statuses": "read",
                },
            )
            return GitHubRESTClient(token)

        return _factory

    deps = OrchestratorDependencies(
        config=config,
        store=store,
        object_store=object_store,
        input_guards=[
            HeuristicsGuard(),
            MLClassifierGuard(required=False),
        ],
        output_guards=[
            CommentFilterGuard(
                link_allowlist=config.guardrails.output.link_allowlist,
                max_chars=config.guardrails.output.max_comment_chars,
            ),
            ActionValidatorGuard(),
        ],
        agent_deps=AgentDependencies(bedrock=None, store=store),
        agent_invoker=_make_agent_invoker(settings.agent_runner_fn)
        if settings.agent_runner_fn
        else None,
        action_invoker=_make_action_invoker(settings.action_executor_fn)
        if settings.action_executor_fn
        else None,
        session_invoker=_make_session_invoker(settings.session_control_fn)
        if settings.session_control_fn
        else None,
        gh_read_factory=_make_gh_read_factory() if settings.github_app_id else None,
    )

    records = event.get("Records")
    if not isinstance(records, list):
        log_event(logger, 30, "Malformed SQS event payload: missing Records list")
        return {"batchItemFailures": []}

    failures: list[dict[str, str]] = []
    for record in records:
        message_id = str(record.get("messageId") or "")
        try:
            body_raw = record.get("body")
            if not isinstance(body_raw, str):
                raise ValueError("SQS record body must be a JSON string")
            envelope = json.loads(body_raw)
            if not isinstance(envelope, dict):
                raise ValueError("SQS record body must decode to a JSON object")
            delivery_id = str(envelope.get("delivery_id") or message_id)
            token = set_correlation_id(delivery_id)
            try:
                result = process_event_envelope(envelope, deps)
                if result.retryable and message_id:
                    failures.append({"itemIdentifier": message_id})
                log_event(
                    logger,
                    20,
                    "Processed SQS event record",
                    route=result.route,
                    handled=result.handled,
                    verdict=result.verdict or "",
                    reason=result.reason,
                )
            finally:
                reset_correlation_id(token)
        except Exception as exc:  # noqa: BLE001 - report per-record partial batch failure
            log_event(
                logger,
                40,
                "Failed to process SQS record",
                message_id=message_id,
                error=str(exc),
            )
            if message_id:
                failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures}
