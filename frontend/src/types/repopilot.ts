/**
 * Shared domain types aligned with backend `core/models.py`.
 * Never add secret fields (private keys, installation tokens, webhook secrets).
 */

export type TrustTier = "trusted" | "known" | "new";
export type Verdict = "clean" | "suspicious" | "blocked";
export type ItemType = "issue" | "pr";
export type PRType =
  | "docs"
  | "small_fix"
  | "medium"
  | "feature"
  | "dependency"
  | "security_sensitive"
  | "breaking";
export type SizeTier = "xs" | "small" | "medium" | "large";
export type RiskLevel = "low" | "medium" | "high";
export type ActionKind = "comment" | "label" | "notify" | "merge" | "revert";
export type EvidenceStatus = "pass" | "fail" | "error" | "skipped";
export type DataMode = "mock" | "live";

export interface Decision {
  allowed: boolean;
  rule: string;
  reason: string;
  evaluatedAt: string;
}

export interface ActionProposal {
  id: string;
  kind: ActionKind;
  target: string;
  summary: string;
  body?: string;
  labels?: string[];
  citedPaths?: string[];
  source: string;
  executed: boolean;
  executedAt?: string;
}

export interface Repo {
  repoId: string;
  owner: string;
  name: string;
  fullName: string;
  defaultBranch: string;
  installationId: number;
  connectionStatus: "connected" | "suspended" | "unverified";
  holidayModeActive: boolean;
  backOn: string | null;
  incidentLevel: 0 | 1 | 2 | 3;
  automationMode: "comment_only" | "comment_and_merge";
  openIssuesCount: number;
  openPrsCount: number;
  pendingApprovalsCount: number;
  quarantinedCount: number;
  lastWebhookAt: string;
}

export interface IssueComment {
  id: string;
  author: string;
  authorAssociation: string;
  body: string;
  createdAt: string;
  isBot?: boolean;
}

export interface IssueItem {
  id: string;
  repoId: string;
  number: number;
  title: string;
  body: string;
  state: "open" | "closed";
  author: string;
  trustTier: TrustTier;
  createdAt: string;
  updatedAt: string;
  labels: string[];
  assignees: string[];
  aiClassification: string;
  priority: "low" | "medium" | "high";
  triageStatus: "triaged" | "pending" | "quarantined" | "duplicate";
  guardVerdict: Verdict;
  duplicateOf?: number;
  suggestedReply?: string;
  citedPaths: string[];
  policyDecision: Decision;
  comments: IssueComment[];
  actionHistory: ActionProposal[];
}

export interface FileChangeItem {
  filename: string;
  status: "added" | "modified" | "removed" | "renamed";
  additions: number;
  deletions: number;
  protected: boolean;
}

export interface CICheckItem {
  name: string;
  status: EvidenceStatus;
  headSha: string;
  durationSec: number;
}

export interface PullRequestItem {
  id: string;
  repoId: string;
  number: number;
  title: string;
  body: string;
  state: "open" | "closed" | "merged";
  author: string;
  trustTier: TrustTier;
  sourceBranch: string;
  targetBranch: string;
  headSha: string;
  baseSha: string;
  createdAt: string;
  updatedAt: string;
  prType: PRType;
  sizeTier: SizeTier;
  riskLevel: RiskLevel;
  guardVerdict: Verdict;
  ciStatus: EvidenceStatus;
  reviewStatus: "approved" | "changes_requested" | "pending" | "none";
  aiSummary: string;
  aiRecommendedAction: string;
  riskFlags: string[];
  protectedPathsTouched: string[];
  files: FileChangeItem[];
  checks: CICheckItem[];
  /** Authoritative backend policy decision — never override with AI recommendation. */
  policyDecision: Decision;
  executionHistory: ActionProposal[];
}

export type ActivityEventType =
  | "webhook_received"
  | "issue_classified"
  | "pr_analyzed"
  | "policy_evaluation"
  | "action_proposed"
  | "action_approved"
  | "action_rejected"
  | "action_executed"
  | "merge_performed"
  | "incident_activated"
  | "session_changed";

export interface ActivityEvent {
  id: string;
  repoId: string;
  timestamp: string;
  actor: string;
  eventType: ActivityEventType;
  outcome: "allowed" | "denied" | "info" | "quarantined" | "error";
  target?: string;
  summary: string;
  details: string;
  correlationId: string;
}

export interface QuarantineItem {
  id: string;
  repoId: string;
  target: string;
  itemType: ItemType;
  itemNumber: number;
  proposedAction: ActionKind;
  actionSummary: string;
  proposedPayload: string;
  reason: string;
  riskFlags: string[];
  policyRule: string;
  createdAt: string;
  status: "pending" | "approved" | "rejected" | "hard_blocked";
  /** True only when backend policy explicitly permits maintainer override. */
  allowsHumanApproval: boolean;
  evidenceSummary: string[];
  decidedBy?: string;
  decidedAt?: string;
  decisionNote?: string;
}

export interface PolicyConfig {
  repoId: string;
  enabled: boolean;
  agentMode: "comment_only" | "comment_and_merge";
  replyToIssues: boolean;
  requireExplicitMergeApproval: boolean;
  requireCiPass: boolean;
  maxAutoMergeLines: number;
  maxCommentsPerHour: number;
  maxLabelsPerHour: number;
  vetoWindowHours: number;
  duplicateThreshold: number;
  protectedPaths: string[];
  allowDocsAutoMerge: boolean;
  allowMediumWithAck: boolean;
  blockSecuritySensitive: boolean;
}

export interface SessionInfo {
  repoId: string;
  sessionId: string | null;
  active: boolean;
  startedBy: string | null;
  startedAt: string | null;
  backOn: string | null;
  timezone: string;
  digestEmailEnabled: boolean;
  digestIssueEnabled: boolean;
  snsAlertsEnabled: boolean;
  webhookSecretConfigured: boolean;
  githubAppKeyConfigured: boolean;
  bedrockModelConfigured: boolean;
  embeddingModelConfigured: boolean;
}
