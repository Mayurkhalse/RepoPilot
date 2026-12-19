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

export function getDataMode(): DataMode {
  return process.env.NEXT_PUBLIC_DATA_MODE === "live" ? "live" : "mock";
}

export function isMockMode(): boolean {
  return getDataMode() === "mock";
}

/**
 * Typed data-provider interface.
 * Live REST endpoints are intentionally NOT invented here; the current AWS backend
 * exposes only POST /webhooks/github (see docs/FRONTEND_IMPLEMENTATION.md).
 */
export const repoPilotApi = {
  async listRepos(): Promise<Repo[]> {
    if (!isMockMode()) throw new BackendNotConnectedError("listRepos");
    return MOCK_REPOS;
  },

  async listIssues(repoId: string): Promise<IssueItem[]> {
    if (!isMockMode()) throw new BackendNotConnectedError("listIssues");
    return MOCK_ISSUES.filter((i) => i.repoId === repoId);
  },

  async listPullRequests(repoId: string): Promise<PullRequestItem[]> {
    if (!isMockMode()) throw new BackendNotConnectedError("listPullRequests");
    return MOCK_PRS.filter((p) => p.repoId === repoId);
  },

  async listActivity(repoId: string): Promise<ActivityEvent[]> {
    if (!isMockMode()) throw new BackendNotConnectedError("listActivity");
    return MOCK_ACTIVITY.filter((e) => e.repoId === repoId).sort(
      (a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
    );
  },

  async listQuarantine(repoId: string): Promise<QuarantineItem[]> {
    if (!isMockMode()) throw new BackendNotConnectedError("listQuarantine");
    return MOCK_QUARANTINE.filter((q) => q.repoId === repoId);
  },

  async getPolicy(repoId: string): Promise<PolicyConfig> {
    if (!isMockMode()) throw new BackendNotConnectedError("getPolicy");
    const policy = MOCK_POLICIES[repoId] ?? MOCK_POLICIES["842103941"];
    if (!policy) throw new Error(`Missing mock policy for repo ${repoId}`);
    return policy;
  },

  async getSession(repoId: string): Promise<SessionInfo> {
    if (!isMockMode()) throw new BackendNotConnectedError("getSession");
    const session = MOCK_SESSIONS[repoId] ?? MOCK_SESSIONS["842103941"];
    if (!session) throw new Error(`Missing mock session for repo ${repoId}`);
    return session;
  },
};
