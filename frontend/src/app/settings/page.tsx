"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Lock, ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Button, Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import { formatTimestamp } from "@/lib/utils/format";
import type { SessionInfo } from "@/types/repopilot";

export default function SettingsPage() {
  const {
    repos,
    selectedRepo,
    setSelectedRepoId,
    sessions,
    updateSessionLocal,
    mockMode,
    authLoading,
    authUser,
    loginUrl,
    pushToast,
  } = useRepoPilot();
  const [liveSession, setLiveSession] = useState<SessionInfo | null>(null);
  const [loading, setLoading] = useState(!mockMode);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadLiveSession = useCallback(async () => {
    if (mockMode) return;
    if (!selectedRepo.repoId) {
      setLiveSession(null);
      setLoading(false);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const info = await repoPilotApi.getSession(selectedRepo.repoId);
      setLiveSession(info);
    } catch (err) {
      setLiveSession(null);
      setError(err instanceof Error ? err.message : "Failed to load session settings");
    } finally {
      setLoading(false);
    }
  }, [mockMode, selectedRepo.repoId]);

  useEffect(() => {
    if (!mockMode) {
      void loadLiveSession();
    }
  }, [mockMode, loadLiveSession]);

  const session = mockMode ? (sessions[selectedRepo.repoId] ?? null) : liveSession;

  async function handleToggleSession() {
    if (!session) return;
    if (mockMode) {
      updateSessionLocal(selectedRepo.repoId, { active: !session.active });
      return;
    }
    setMutating(true);
    setError(null);
    try {
      const action = session.active ? "stop" : "start";
      const res = await repoPilotApi.mutateSession(selectedRepo.repoId, action);
      pushToast({
        tone: "success",
        title: res.active ? "Holiday session started" : "Holiday session ended",
      });
      await loadLiveSession();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to update session";
      setError(msg);
      pushToast({ tone: "danger", title: "Session update failed", description: msg });
    } finally {
      setMutating(false);
    }
  }

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view settings"
        description="Authenticate with GitHub to manage repository holiday sessions."
        action={
          <a
            href={loginUrl}
            className="inline-flex rounded-md border border-border bg-fg px-3 py-1.5 text-xs font-medium text-canvas hover:opacity-90"
          >
            Sign in with GitHub
          </a>
        }
      />
    );
  }

  if (loading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-10 w-64" />
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Skeleton className="h-48 w-full" />
          <Skeleton className="h-48 w-full" />
        </div>
      </div>
    );
  }

  if (!session) {
    return (
      <div className="space-y-3">
        {error && (
          <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
            {error}
          </div>
        )}
        <EmptyState
          title="Settings unavailable"
          description={error ?? "Select a connected repository to view settings."}
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-fg">Settings</h1>
        <p className="text-xs text-fg-muted">
          Repository connection, holiday session info, and safe configuration status. Secrets, keys, and tokens are never exposed in the browser.
        </p>
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>Repository & GitHub App connection</CardHeader>
          <dl className="divide-y divide-border-muted text-xs">
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Repository</dt>
              <dd className="font-medium text-fg">{selectedRepo.fullName}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Repository ID</dt>
              <dd className="font-mono text-fg">{selectedRepo.repoId}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Installation ID</dt>
              <dd className="font-mono text-fg">{selectedRepo.installationId}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Binding status</dt>
              <dd>
                <Badge tone="open">
                  <ShieldCheck className="h-3 w-3" /> {selectedRepo.connectionStatus}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Active repo switcher</dt>
              <dd>
                <select
                  aria-label="Switch repository"
                  value={selectedRepo.repoId}
                  onChange={(e) => setSelectedRepoId(e.target.value)}
                  className="rounded-md border border-border bg-canvas px-2 py-1 text-xs text-fg"
                >
                  {repos.map((r) => (
                    <option key={r.repoId} value={r.repoId}>
                      {r.fullName}
                    </option>
                  ))}
                </select>
              </dd>
            </div>
          </dl>
        </Card>

        <Card>
          <CardHeader>
            <span>Holiday session</span>
            <Badge tone={session.active ? "accent" : "neutral"}>
              {session.active ? "Active" : "Inactive"}
            </Badge>
          </CardHeader>
          <dl className="divide-y divide-border-muted text-xs">
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Session ID</dt>
              <dd className="font-mono text-fg">{session.sessionId ?? "—"}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Started by</dt>
              <dd className="text-fg">{session.startedBy ?? "—"}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Started at</dt>
              <dd className="text-fg">{session.startedAt ? formatTimestamp(session.startedAt) : "—"}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Return date</dt>
              <dd className="text-fg">{session.backOn ?? "Not set"}</dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">{mockMode ? "Mock toggle" : "Holiday control"}</dt>
              <dd>
                <Button size="sm" disabled={mutating} onClick={() => void handleToggleSession()}>
                  {mutating
                    ? "Updating…"
                    : session.active
                      ? mockMode
                        ? "Pause (mock)"
                        : "End holiday session"
                      : mockMode
                        ? "Activate (mock)"
                        : "Start holiday session"}
                </Button>
              </dd>
            </div>
          </dl>
        </Card>

        <Card>
          <CardHeader>Notification preferences</CardHeader>
          <div className="space-y-3 p-4 text-xs">
            <label className="flex items-center justify-between">
              <span className="text-fg">Welcome-back digest issue</span>
              <input
                type="checkbox"
                checked={session.digestIssueEnabled}
                disabled={!mockMode}
                onChange={(e) =>
                  updateSessionLocal(selectedRepo.repoId, {
                    digestIssueEnabled: e.target.checked,
                  })
                }
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">Digest email notification</span>
              <input
                type="checkbox"
                checked={session.digestEmailEnabled}
                disabled={!mockMode}
                onChange={(e) =>
                  updateSessionLocal(selectedRepo.repoId, {
                    digestEmailEnabled: e.target.checked,
                  })
                }
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">External alarm alerts</span>
              <input
                type="checkbox"
                checked={session.snsAlertsEnabled}
                disabled={!mockMode}
                onChange={(e) =>
                  updateSessionLocal(selectedRepo.repoId, {
                    snsAlertsEnabled: e.target.checked,
                  })
                }
              />
            </label>
          </div>
        </Card>

        <Card>
          <CardHeader>
            <span className="flex items-center gap-1.5">
              <Lock className="h-4 w-4 text-fg-muted" /> Backend secrets & models (status only)
            </span>
          </CardHeader>
          <dl className="divide-y divide-border-muted text-xs">
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Webhook HMAC secret</dt>
              <dd>
                <Badge tone={session.webhookSecretConfigured ? "open" : "attention"}>
                  {session.webhookSecretConfigured ? "Configured (hidden)" : "Not configured"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">GitHub App private key</dt>
              <dd>
                <Badge tone={session.githubAppKeyConfigured ? "open" : "attention"}>
                  {session.githubAppKeyConfigured ? "Configured (hidden)" : "Not configured"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Chat LLM model</dt>
              <dd>
                <Badge tone={session.bedrockModelConfigured ? "open" : "attention"}>
                  {session.bedrockModelConfigured ? "Configured" : "Not configured"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Embedding model</dt>
              <dd>
                <Badge tone={session.embeddingModelConfigured ? "open" : "attention"}>
                  {session.embeddingModelConfigured ? "Configured" : "Not configured"}
                </Badge>
              </dd>
            </div>
          </dl>
        </Card>
      </div>
    </div>
  );
}
