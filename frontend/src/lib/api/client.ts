import {
  MOCK_ACTIVITY,
  MOCK_ISSUES,
  MOCK_POLICIES,
  MOCK_PRS,
  MOCK_QUARANTINE,
  MOCK_REPOS,
  MOCK_SESSIONS,
} from "@/lib/mocks/data";
import type {
  ActivityEvent,
  DataMode,
  IssueItem,
  PolicyConfig,
  PullRequestItem,
  QuarantineItem,
  Repo,
  SessionInfo,
} from "@/types/repopilot";

export class BackendNotConnectedError extends Error {
  constructor(operation: string) {
    super(
      `Live backend API is not yet deployed for '${operation}'. ` +
        "Set NEXT_PUBLIC_DATA_MODE=mock for local preview or see docs/FRONTEND_IMPLEMENTATION.md."
    );
    this.name = "BackendNotConnectedError";
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export interface AuthUser {
  userId: number;
  login: string;
  avatarUrl: string;
  csrfToken: string;
  expiresAt: string;
}

export function getDataMode(): DataMode {
  return process.env.NEXT_PUBLIC_DATA_MODE === "live" ? "live" : "mock";
}

export function isMockMode(): boolean {
  return getDataMode() === "mock";
}

export function getApiBaseUrl(): string {
  return (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");
}

let _csrfToken = "";
let _unauthorizedHandler: (() => void) | null = null;
let _unauthorizedNotified = false;

export function setCsrfToken(token: string): void {
  _csrfToken = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  _unauthorizedHandler = handler;
  _unauthorizedNotified = false;
}

export function resetUnauthorizedNotification(): void {
  _unauthorizedNotified = false;
}

export function sanitizeNextPath(raw: string | null | undefined): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) {
    return "/";
  }
  if (raw === "/login" || raw.startsWith("/login?")) {
    return "/";
  }
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i);
    if (code < 32 || code === 127) return "/";
  }
  return raw;
}

export function buildExpiredLoginPath(currentRoute: string | null | undefined): string {
  const raw = currentRoute || "/";
  if (raw === "/login" || raw.startsWith("/login?")) {
    return "";
  }
  const safe = sanitizeNextPath(raw);
  return `/login?expired=1&next=${encodeURIComponent(safe)}`;
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (options.method || "GET").toUpperCase();
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && _csrfToken) {
    headers.set("X-CSRF-Token", _csrfToken);
  }
  const resp = await fetch(`${getApiBaseUrl()}${path}`, {
    ...options,
    method,
    headers,
    credentials: "include",
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errBody = (await resp.json()) as { detail?: string; error?: string };
      detail = errBody.detail || errBody.error || detail;
    } catch {
      // keep status text
    }
    if (resp.status === 401 && path !== "/api/auth/me" && _unauthorizedHandler) {
      _csrfToken = "";
      if (!_unauthorizedNotified) {
        _unauthorizedNotified = true;
        _unauthorizedHandler();
      }
    }
    throw new ApiError(resp.status, detail);
  }
  if (path === "/api/auth/me") {
    _unauthorizedNotified = false;
  }
  return (await resp.json()) as T;
}

export function getGitHubLoginUrl(nextPath = "/"): string {
  const safe = sanitizeNextPath(nextPath);
  return `${getApiBaseUrl()}/api/auth/login?next=${encodeURIComponent(safe)}`;
}

/**
 * Typed data-provider interface.
 * In `live` mode, calls the authenticated FastAPI backend under `/api/*` and NEVER
 * falls back silently to mock data.
 */
export const repoPilotApi = {
  async getMe(): Promise<AuthUser> {
    const res = await requestJson<{ user: AuthUser }>("/api/auth/me");
    setCsrfToken(res.user.csrfToken);
    return res.user;
  },

  async logout(): Promise<void> {
    await requestJson<{ ok: boolean }>("/api/auth/logout", { method: "POST" });
    setCsrfToken("");
  },

  async listRepos(): Promise<Repo[]> {
    if (isMockMode()) return MOCK_REPOS;
    const res = await requestJson<{ repos: Repo[] }>("/api/repos");
    return res.repos;
  },

  async listIssues(repoId: string): Promise<IssueItem[]> {
    if (isMockMode()) return MOCK_ISSUES.filter((i) => i.repoId === repoId);
    const res = await requestJson<{ issues: IssueItem[] }>(
      `/api/repos/${encodeURIComponent(repoId)}/issues`
    );
    return res.issues;
  },

  async listPullRequests(repoId: string): Promise<PullRequestItem[]> {
    if (isMockMode()) return MOCK_PRS.filter((p) => p.repoId === repoId);
    const res = await requestJson<{ pullRequests: PullRequestItem[] }>(
      `/api/repos/${encodeURIComponent(repoId)}/pull-requests`
    );
    return res.pullRequests;
  },

  async listActivity(repoId: string): Promise<ActivityEvent[]> {
    if (isMockMode()) {
      return MOCK_ACTIVITY.filter((e) => e.repoId === repoId).sort(
        (a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
      );
    }
    const res = await requestJson<{ events: ActivityEvent[] }>(
      `/api/repos/${encodeURIComponent(repoId)}/activity`
    );
    return res.events;
  },

  async listQuarantine(repoId: string): Promise<QuarantineItem[]> {
    if (isMockMode()) return MOCK_QUARANTINE.filter((q) => q.repoId === repoId);
    const res = await requestJson<{ items: QuarantineItem[] }>(
      `/api/repos/${encodeURIComponent(repoId)}/quarantine`
    );
    return res.items;
  },

  async decideQuarantine(
    repoId: string,
    itemId: string,
    decision: "release" | "reject",
    note = ""
  ): Promise<{ ok: boolean; state: string; requiresRescreen: boolean }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/quarantine/${encodeURIComponent(itemId)}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, note }),
    });
  },

  async getPolicy(repoId: string): Promise<PolicyConfig> {
    if (isMockMode()) {
      const policy = MOCK_POLICIES[repoId] ?? MOCK_POLICIES["842103941"];
      if (!policy) throw new Error(`Missing mock policy for repo ${repoId}`);
      return policy;
    }
    const res = await requestJson<{ policy: PolicyConfig }>(
      `/api/repos/${encodeURIComponent(repoId)}/policy`
    );
    return res.policy;
  },

  async updatePolicy(repoId: string, policy: Record<string, unknown>): Promise<PolicyConfig> {
    const res = await requestJson<{ ok: boolean; policy: PolicyConfig }>(
      `/api/repos/${encodeURIComponent(repoId)}/policy`,
      { method: "PUT", body: JSON.stringify(policy) }
    );
    return res.policy;
  },

  async getSession(repoId: string): Promise<SessionInfo> {
    if (isMockMode()) {
      const session = MOCK_SESSIONS[repoId] ?? MOCK_SESSIONS["842103941"];
      if (!session) throw new Error(`Missing mock session for repo ${repoId}`);
      return session;
    }
    const res = await requestJson<{ session: SessionInfo }>(
      `/api/repos/${encodeURIComponent(repoId)}/session`
    );
    return res.session;
  },

  async mutateSession(
    repoId: string,
    action: "start" | "stop" | "status",
    backOn?: string
  ): Promise<{ ok: boolean; active: boolean; sessionId: string | null }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/session`, {
      method: "POST",
      body: JSON.stringify({ action, back_on: backOn ?? null }),
    });
  },

  async approvePr(repoId: string, prNumber: number, headSha?: string): Promise<{ ok: boolean; headSha: string }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/prs/${prNumber}/approve`, {
      method: "POST",
      body: JSON.stringify({ head_sha: headSha ?? null }),
    });
  },

  async vetoPr(repoId: string, prNumber: number, reason = "Vetoed from dashboard"): Promise<{ ok: boolean; vetoedJobs?: number; inFlightWarning?: string | null }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/prs/${prNumber}/veto`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  },

  async getPolicyWithMeta(repoId: string): Promise<{
    policy: Record<string, unknown>;
    source: string;
    version: number;
    updatedBy: string;
    updatedAt: string;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/policy`);
  },

  async getRepoStatus(repoId: string): Promise<{
    repoId: string;
    fullName: string;
    workerRunning: boolean;
    sessionActive: boolean;
    incidentLevel: number;
    breakerTripped: boolean;
    mergeExecutionEnabled: boolean;
    queue: { available: boolean; pending: number; running: number; done: number; dead: number };
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/status`);
  },

  async listRepoJobs(
    repoId: string,
    status = ""
  ): Promise<{
    jobs: Array<{
      id: number;
      groupKey: string;
      status: string;
      attempts: number;
      maxAttempts: number;
      lastError: string | null;
      createdAt: string;
      updatedAt: string;
      eventName: string;
    }>;
    stats: {
      available: boolean;
      pending: number;
      running: number;
      done: number;
      dead: number;
      lastSuccessAt: string | null;
      oldestPendingAt: string | null;
    };
    total: number;
  }> {
    const q = status ? `?status=${encodeURIComponent(status)}` : "";
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/jobs${q}`);
  },

  async listApprovals(repoId: string): Promise<{
    approvals: Array<{
      repoId: string;
      prNumber: number;
      title: string;
      headSha: string;
      ciStatus: string;
      guardVerdict: string;
      approvals: Array<{ user: string | null; headSha: string | null; approvedAt: string | null }>;
      vetoed: boolean;
      mergeExecutionEnabled: boolean;
      updatedAt: string;
    }>;
    total: number;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/approvals`);
  },

  async listDigests(repoId: string): Promise<{
    digests: Array<{
      session_id?: string;
      s3_key?: string;
      event_count?: number;
      status?: string;
      created_at?: string;
    }>;
    total: number;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/digests`);
  },

  async generateDigest(
    repoId: string,
    sessionId: string
  ): Promise<{ ok: boolean; digest: { sessionId: string; s3Key: string; status: string; idempotentHit?: boolean } }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/digests/${encodeURIComponent(sessionId)}`,
      { method: "POST" }
    );
  },

  async listIncidents(repoId: string): Promise<{
    active: { incident_id?: string; level?: number; trigger?: string; created_at?: string } | null;
    history: Array<{ incident_id?: string; level?: number; trigger?: string; created_at?: string }>;
    total: number;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/incidents`);
  },

  async declareIncident(
    repoId: string,
    level: number,
    trigger: string
  ): Promise<{ ok: boolean; incidentId: string; level: number }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/incidents`, {
      method: "POST",
      body: JSON.stringify({ level, trigger }),
    });
  },

  async listNotifications(repoId: string): Promise<{
    deliveries: Array<{
      id: number;
      channel: string;
      eventKind: string;
      target: string;
      status: string;
      attempts: number;
      lastError: string | null;
      createdAt: string;
    }>;
    total: number;
    webhookConfigured: boolean;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/notifications`);
  },

  async getNotificationPrefs(repoId: string): Promise<{
    preferences: {
      repoId: string;
      digestIssueEnabled: boolean;
      digestWebhookEnabled: boolean;
      incidentWebhookEnabled: boolean;
      approvalWebhookEnabled: boolean;
      updatedBy: string;
      updatedAt: string;
    };
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/notifications/preferences`);
  },

  async updateNotificationPrefs(
    repoId: string,
    prefs: {
      digest_issue_enabled: boolean;
      digest_webhook_enabled: boolean;
      incident_webhook_enabled: boolean;
      approval_webhook_enabled: boolean;
    }
  ): Promise<{
    ok: boolean;
    preferences: {
      repoId: string;
      digestIssueEnabled: boolean;
      digestWebhookEnabled: boolean;
      incidentWebhookEnabled: boolean;
      approvalWebhookEnabled: boolean;
      updatedBy: string;
      updatedAt: string;
    };
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/notifications/preferences`, {
      method: "PUT",
      body: JSON.stringify(prefs),
    });
  },

  async getArchitecture(repoId: string): Promise<{
    architecture: {
      nodeCount: number;
      fileCount: number;
      edgeCount: number;
      cycles: string[][];
      hotspots: Array<{ path: string; inDegree: number; outDegree: number; totalCoupling: number }>;
    };
    updatedAt: string | null;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/architecture`);
  },

  async getDocsIntelligence(repoId: string): Promise<{
    docs: {
      filesScanned: number;
      totalPublicSymbols: number;
      documentedSymbols: number;
      documentationCoverageRatio: number | null;
      formula: string;
      findings: Array<{ path: string; line: number; symbol: string; kind: string; suggestion: string }>;
    };
    updatedAt: string | null;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/docs`);
  },

  async getRepoHealth(repoId: string): Promise<{
    latest: {
      createdAt?: string;
      summary: string;
      warnings: string[];
      metrics: Record<string, number | null>;
      formulas: Record<string, string>;
    } | null;
    history: Array<{ createdAt?: string; summary: string }>;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/health`);
  },

  async getContributors(repoId: string): Promise<{
    note: string;
    collaborators: Array<{
      login: string;
      prsAuthored: number;
      approvalsRecorded: number;
      issuesAuthored: number;
    }>;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/contributors`);
  },

  async getLanguages(repoId: string): Promise<{
    detected: string[];
    adapters: Array<{ language: string; extensions: string[]; checks: string[] }>;
    forges: Record<string, { status: string; liveVerified: boolean; auth: string }>;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/languages`);
  },

  async listIntelligenceJobs(
    repoId: string,
    limit = 20,
    offset = 0
  ): Promise<{
    jobs: Array<{
      id: number;
      groupKey: string;
      status: string;
      attempts: number;
      maxAttempts: number;
      lastError: string | null;
      createdAt: string;
      updatedAt: string;
      eventName: string;
    }>;
    total: number;
    limit: number;
    offset: number;
    latestScan: {
      sha?: string;
      trigger?: string;
      fileCount?: number;
      nodeCount?: number;
      cycleCount?: number;
      status?: string;
      reason?: string;
      complete?: boolean;
      partial?: boolean;
      treeTruncated?: boolean;
      maxFilesReached?: boolean;
      maxBytesReached?: boolean;
      eligibleFiles?: number;
      fetchedFiles?: number;
      skippedFiles?: number;
      skipReasons?: Record<string, number>;
      updated_at?: string;
    } | null;
  }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/intelligence/jobs?limit=${limit}&offset=${offset}`
    );
  },

  async enqueueIntelligenceJob(
    repoId: string,
    jobType:
      | "repository_scan"
      | "post_merge_evaluation"
      | "generated_test_proposal"
      | "repository_health_update",
    payload: Record<string, unknown> = {},
    dedupKey = ""
  ): Promise<{ ok: boolean; accepted: boolean; jobId: string; jobType: string }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/intelligence/jobs/${encodeURIComponent(jobType)}`,
      {
        method: "POST",
        body: JSON.stringify({ payload, dedup_key: dedupKey }),
      }
    );
  },

  async listSandboxRuns(
    repoId: string,
    limit = 10,
    offset = 0
  ): Promise<{
    runs: Array<{
      id: string;
      language: string;
      command: string;
      status: string;
      durationMs: number;
      outputExcerpt: string;
      created_at: string;
    }>;
    total?: number;
    limit?: number;
    offset?: number;
  }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/intelligence/sandbox-runs?limit=${limit}&offset=${offset}`
    );
  },

  async listGeneratedTests(
    repoId: string,
    limit = 10,
    offset = 0
  ): Promise<{
    tests: Array<{
      id: string;
      filePath: string;
      status: string;
      rationale: string;
      syntaxValidatedOnly?: boolean;
      created_at: string;
    }>;
    total?: number;
    limit?: number;
    offset?: number;
  }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/intelligence/generated-tests?limit=${limit}&offset=${offset}`
    );
  },

  async listPostMerge(
    repoId: string,
    limit = 10,
    offset = 0
  ): Promise<{
    events: Array<{
      prNumber: number;
      mergeSha: string;
      correlationNote: string;
      requiresHumanApproval: boolean;
      status: string;
      title: string;
    }>;
    total?: number;
    limit?: number;
    offset?: number;
  }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/intelligence/post-merge?limit=${limit}&offset=${offset}`
    );
  },

  async listFeedback(repoId: string): Promise<{
    totalSignals: number;
    bySignalKind: Record<string, number>;
    policyMutationMode: string;
  }> {
    return requestJson(`/api/repos/${encodeURIComponent(repoId)}/intelligence/feedback`);
  },

  async listMergeExecutions(
    repoId: string,
    limit = 20,
    offset = 0
  ): Promise<{
    executions: Array<{
      execId: string;
      repoId: string;
      title: string;
      summary: string;
      baseBranch: string;
      expectedBaseSha: string;
      executionBranch: string;
      changedFiles: string[];
      proposalDigest: string;
      status: string;
      autoMergeAllowed: boolean;
      createdBy: string;
      approval: {
        approvedBy: string;
        approvedAt: string;
        proposalDigest: string;
      } | null;
      validation: { mode: string; codeExecuted: boolean } | null;
      pullRequestNumber: number | null;
      pullRequestUrl: string | null;
      failureReason: string | null;
      auditLog: Array<{ seq: number; from: string | null; to: string; actor: string; at: string }>;
      created_at: string;
    }>;
    total: number;
    enabled: boolean;
    autoMergeAllowed: boolean;
  }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/merge-executions?limit=${limit}&offset=${offset}`
    );
  },

  async approveMergeExecution(
    repoId: string,
    execId: string,
    proposalDigest: string,
    note = ""
  ): Promise<{ ok: boolean }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/merge-executions/${encodeURIComponent(execId)}/approve`,
      {
        method: "POST",
        body: JSON.stringify({ proposal_digest: proposalDigest, note }),
      }
    );
  },

  async rejectMergeExecution(
    repoId: string,
    execId: string,
    reason = ""
  ): Promise<{ ok: boolean }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/merge-executions/${encodeURIComponent(execId)}/reject`,
      { method: "POST", body: JSON.stringify({ reason }) }
    );
  },

  async executeMergeExecution(repoId: string, execId: string): Promise<{ ok: boolean }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/merge-executions/${encodeURIComponent(execId)}/execute`,
      { method: "POST" }
    );
  },

  async cancelMergeExecution(
    repoId: string,
    execId: string,
    reason = ""
  ): Promise<{ ok: boolean }> {
    return requestJson(
      `/api/repos/${encodeURIComponent(repoId)}/merge-executions/${encodeURIComponent(execId)}/cancel`,
      { method: "POST", body: JSON.stringify({ reason }) }
    );
  },
};
