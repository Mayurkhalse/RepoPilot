"""Shared Pydantic domain models for RepoPilot."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

TrustTier = Literal["trusted", "known", "new"]
Verdict = Literal["clean", "suspicious", "blocked"]
ItemType = Literal["issue", "pr"]
PRType = Literal[
    "docs",
    "small_fix",
    "medium",
    "feature",
    "dependency",
    "security_sensitive",
    "breaking",
]
SizeTier = Literal["xs", "small", "medium", "large"]
RiskLevel = Literal["low", "medium", "high"]
ActionKind = Literal["comment", "label", "notify", "merge", "revert"]
EvidenceStatus = Literal["pass", "fail", "error", "skipped"]


class EventKind(StrEnum):
    SESSION_STARTED = "session_started"
    ITEM_OPENED = "item_opened"
    ITEM_COMMENTED = "item_commented"
    ITEM_CLOSED = "item_closed"
    ITEM_MERGED_BY_HUMAN = "item_merged_by_human"
    GUARD_SCREENED = "guard_screened"
    GUARD_BLOCKED = "guard_blocked"
    CLASSIFIED = "classified"
    REPLY_POSTED = "reply_posted"
    REPLY_BLOCKED = "reply_blocked"
    LABEL_APPLIED = "label_applied"
    DUPLICATE_FLAGGED = "duplicate_flagged"
    VERIFICATION_STARTED = "verification_started"
    VERIFICATION_FINISHED = "verification_finished"
    VETO_WINDOW_STARTED = "veto_window_started"
    VETOED = "vetoed"
    MERGED_BY_AGENT = "merged_by_agent"
    MERGE_REFUSED = "merge_refused"
    POST_MERGE_FAILED = "post_merge_failed"
    REVERT_OPENED = "revert_opened"
    BREAKER_TRIPPED = "breaker_tripped"
    INCIDENT_DECLARED = "incident_declared"
    INCIDENT_LEVEL_CHANGED = "incident_level_changed"
    INCIDENT_RESOLVED = "incident_resolved"
    SESSION_ENDED = "session_ended"
    # Feedback events logged in MVP for future roadmap learning (§20.1)
    FEEDBACK_LABEL_CORRECTED = "feedback_label_corrected"
    FEEDBACK_REPLY_EDITED = "feedback_reply_edited"
    FEEDBACK_REPLY_DELETED = "feedback_reply_deleted"
    FEEDBACK_MERGE_VETOED = "feedback_merge_vetoed"
    FEEDBACK_QUARANTINE_RELEASED = "feedback_quarantine_released"
    FEEDBACK_DUPLICATE_REJECTED = "feedback_duplicate_rejected"
    FEEDBACK_SUGGESTION_ACCEPTED = "feedback_suggestion_accepted"
    FEEDBACK_SUGGESTION_REJECTED = "feedback_suggestion_rejected"


def utc_now() -> datetime:
    return datetime.now(UTC)


def trust_tier_from_association(author_association: str | None) -> TrustTier:
    """Derive trust tier strictly from GitHub author_association."""
    assoc = (author_association or "").upper().strip()
    if assoc in {"OWNER", "MEMBER", "COLLABORATOR"}:
        return "trusted"
    if assoc == "CONTRIBUTOR":
        return "known"
    return "new"


class RepoRef(BaseModel):
    repo_id: str
    full_name: str
    installation_id: int
    default_branch: str = "main"


class ItemRef(BaseModel):
    repo_id: str
    item_type: ItemType
    number: int
    head_sha: str | None = None
    author_login: str = ""
    author_association: str = "NONE"

    @property
    def target(self) -> str:
        return f"{self.item_type}#{self.number}"


class FileChange(BaseModel):
    filename: str
    status: Literal["added", "modified", "removed", "renamed", "copied", "changed"] = "modified"
    additions: int = Field(default=0, ge=0)
    deletions: int = Field(default=0, ge=0)
    previous_filename: str | None = None

    @property
    def changes(self) -> int:
        return self.additions + self.deletions


class NormalisedText(BaseModel):
    field: str
    text: str
    original_len: int = Field(ge=0)
    stripped_features: list[str] = Field(default_factory=list)
    decoded_payloads: list[str] = Field(default_factory=list)


class GuardResult(BaseModel):
    plugin: str
    score: float = Field(ge=0.0, le=1.0)
    verdict_hint: Verdict
    reasons: list[str] = Field(default_factory=list)


class CombinedGuardVerdict(BaseModel):
    verdict: Verdict
    score: float = Field(ge=0.0, le=1.0)
    trust_tier: TrustTier
    layer_results: list[GuardResult] = Field(default_factory=list)
    fields_screened: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class PRFacts(BaseModel):
    """Structured PR metadata only — never contains raw contributor text."""

    number: int = Field(gt=0)
    base_sha: str
    head_sha: str
    files: list[FileChange] = Field(default_factory=list)
    additions: int = Field(default=0, ge=0)
    deletions: int = Field(default=0, ge=0)
    trust_tier: TrustTier
    guard_verdict: Verdict


class Classification(BaseModel):
    type: PRType
    size_tier: SizeTier
    risk_level: RiskLevel
    protected_paths_touched: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    kind: str
    status: EvidenceStatus
    head_sha: str
    detail: dict[str, Any] = Field(default_factory=dict)
    s3_report_key: str | None = None
    recorded_at: datetime = Field(default_factory=utc_now)


class Decision(BaseModel):
    allowed: bool
    rule: str
    reason: str


class ActionProposal(BaseModel):
    kind: ActionKind
    target: str
    payload: dict[str, Any] = Field(default_factory=dict)
    source: str
    prompt_version: str | None = None


class ActionResult(BaseModel):
    allowed: bool
    executed: bool
    kind: ActionKind
    target: str
    rule: str
    reason: str
    external_id: str | None = None


class KnowledgeHit(BaseModel):
    path: str
    chunk_id: str
    excerpt: str
    score: float = Field(ge=-1.0, le=1.0)
    source_type: Literal["readme", "docs", "closed_issues", "code"] = "docs"


class DuplicateCandidate(BaseModel):
    number: int
    title: str
    similarity: float = Field(ge=-1.0, le=1.0)
    confirmed: bool = False
    reason: str = ""


class RepoState(BaseModel):
    breaker_tripped: bool = False
    incident_level: int = Field(default=0, ge=0, le=3)
    merges_this_hour: int = Field(default=0, ge=0)
    session_active: bool = False


class SessionRecord(BaseModel):
    session_id: str
    repo_id: str
    status: Literal["active", "ended"] = "active"
    started_by: str
    started_at: datetime = Field(default_factory=utc_now)
    back_on: str
    config_s3_key: str = ""
    ended_at: datetime | None = None


class ActivityEvent(BaseModel):
    event_id: str
    session_id: str
    kind: EventKind
    item_ref: str = ""
    actor: str = "repopilot"
    summary: str
    decision: str = ""
    reason: str = ""
    correlation_id: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class MergeJob(BaseModel):
    job_id: str
    repo_id: str
    pr_number: int
    status: Literal["awaiting_veto", "vetoed", "merged", "refused", "escalated"] = "awaiting_veto"
    verified_sha: str
    veto_until: datetime
    schedule_name: str = ""
    merge_commit_sha: str | None = None
    reason: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class IncidentRecord(BaseModel):
    incident_id: str
    repo_id: str
    trigger: str
    level: int = Field(ge=0, le=3)
    opened_at: datetime = Field(default_factory=utc_now)
    resolved_at: datetime | None = None
    emails_sent: int = 0
    backlog_size: int = 0


class ItemContext(BaseModel):
    """Structured context supplied to output guards."""

    repo_id: str
    item_type: ItemType
    number: int
    verdict: Verdict
    has_policy_decision: bool = False
    policy_allowed: bool = False
    has_cited_source: bool = False
    retrieved_paths: list[str] = Field(default_factory=list)
    fallback_reply: str = ""
    is_fallback_reply: bool = False
    head_sha: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    back_on: str = ""


class NormalizedWebhookEvent(BaseModel):
    delivery_id: str
    event_name: str
    action: str = ""
    repo: RepoRef
    item: ItemRef | None = None
    sender_login: str = ""
    sender_association: str = "NONE"
    comment_body: str | None = None
    title: str | None = None
    body: str | None = None
    branch_name: str | None = None
    commit_messages: list[str] = Field(default_factory=list)
    diff_lines: list[str] = Field(default_factory=list)
    raw_meta: dict[str, Any] = Field(default_factory=dict)
