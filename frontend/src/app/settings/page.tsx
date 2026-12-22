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
  const [prefs, setPrefs] = useState<{
    digestIssueEnabled: boolean;
    digestWebhookEnabled: boolean;
    incidentWebhookEnabled: boolean;
    approvalWebhookEnabled: boolean;
  }>({
    digestIssueEnabled: false,
    digestWebhookEnabled: true,
    incidentWebhookEnabled: true,
    approvalWebhookEnabled: true,
  });
  const [digests, setDigests] = useState<
    Array<{ session_id?: string; s3_key?: string; event_count?: number; status?: string }>
  >([]);
  const [deliveries, setDeliveries] = useState<
    Array<{ id: number; channel: string; eventKind: string; status: string; attempts: number }>
  >([]);
  const [webhookConfigured, setWebhookConfigured] = useState(false);
  const [activeIncident, setActiveIncident] = useState<{
    level?: number;
    trigger?: string;
  } | null>(null);
  const [loading, setLoading] = useState(!mockMode);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadLiveSettings = useCallback(async () => {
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
      const [info, prefRes, digRes, notifRes, incRes] = await Promise.all([
        repoPilotApi.getSession(selectedRepo.repoId),
        repoPilotApi.getNotificationPrefs(selectedRepo.repoId).catch(() => null),
        repoPilotApi.listDigests(selectedRepo.repoId).catch(() => ({ digests: [] })),
        repoPilotApi
          .listNotifications(selectedRepo.repoId)
          .catch(() => ({ deliveries: [], webhookConfigured: false })),
        repoPilotApi.listIncidents(selectedRepo.repoId).catch(() => ({ active: null })),
      ]);
      setLiveSession(info);
      if (prefRes) setPrefs(prefRes.preferences);
      setDigests(digRes.digests);
      setDeliveries(notifRes.deliveries);
      setWebhookConfigured(notifRes.webhookConfigured);
      setActiveIncident(incRes.active);
    } catch (err) {
      setLiveSession(null);
      setError(err instanceof Error ? err.message : "Failed to load session settings");
    } finally {
      setLoading(false);
    }
  }, [mockMode, selectedRepo.repoId]);

  useEffect(() => {
    if (!mockMode) {
      void loadLiveSettings();
    }
  }, [mockMode, loadLiveSettings]);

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
      await loadLiveSettings();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to update session";
      setError(msg);
      pushToast({ tone: "danger", title: "Session update failed", description: msg });
    } finally {
      setMutating(false);
    }
  }

  async function handlePrefChange(patch: Partial<typeof prefs>) {
    const next = { ...prefs, ...patch };
    if (mockMode) {
      updateSessionLocal(selectedRepo.repoId, {
        digestIssueEnabled: next.digestIssueEnabled,
        digestEmailEnabled: next.digestWebhookEnabled,
        snsAlertsEnabled: next.incidentWebhookEnabled,
      });
      return;
    }
    setMutating(true);
    setError(null);
    try {
      const res = await repoPilotApi.updateNotificationPrefs(selectedRepo.repoId, {
        digest_issue_enabled: next.digestIssueEnabled,
        digest_webhook_enabled: next.digestWebhookEnabled,
        incident_webhook_enabled: next.incidentWebhookEnabled,
        approval_webhook_enabled: next.approvalWebhookEnabled,
      });
      setPrefs(res.preferences);
      pushToast({ tone: "success", title: "Notification preferences saved" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to save notification preferences";
      setError(msg);
      pushToast({ tone: "danger", title: "Update failed", description: msg });
    } finally {
      setMutating(false);
    }
  }

  async function handleIncident(level: number, trigger: string) {
    if (mockMode) return;
    setMutating(true);
    setError(null);
    try {
      await repoPilotApi.declareIncident(selectedRepo.repoId, level, trigger);
      pushToast({
        tone: level === 0 ? "success" : "warning",
        title: level === 0 ? "Incident cleared" : `Incident level ${level} declared`,
      });
      await loadLiveSettings();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Incident update failed";
      setError(msg);
      pushToast({ tone: "danger", title: "Incident update failed", description: msg });
    } finally {
      setMutating(false);
    }
  }

  async function handleGenerateDigest() {
    if (!session?.sessionId || mockMode) return;
    setMutating(true);
    setError(null);
    try {
      const res = await repoPilotApi.generateDigest(selectedRepo.repoId, session.sessionId);
      pushToast({
        tone: "success",
        title: res.digest.idempotentHit ? "Digest already exists" : "Digest generated",
        description: res.digest.s3Key,
      });
      await loadLiveSettings();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Digest generation failed";
      setError(msg);
      pushToast({ tone: "danger", title: "Digest failed", description: msg });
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
          Repository connection, holiday session info, incidents, digests, and notification preferences. Secrets, keys, and tokens are never exposed in the browser.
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
              <dd className="flex gap-2">
                {!mockMode && session.sessionId && (
                  <Button size="sm" disabled={mutating} onClick={() => void handleGenerateDigest()}>
                    Digest
                  </Button>
                )}
                <Button size="sm" disabled={mutating} onClick={() => void handleToggleSession()}>
                  {mutating
                    ? "Updating…"
                    : session.active
                      ? mockMode
                        ? "Pause (mock)"
                        : "End session"
                      : mockMode
                        ? "Activate (mock)"
                        : "Start session"}
                </Button>
              </dd>
            </div>
          </dl>
        </Card>

        <Card>
          <CardHeader>
            <span>Notification preferences</span>
            {!mockMode && (
              <Badge tone={webhookConfigured ? "open" : "attention"}>
                {webhookConfigured ? "Webhook ready" : "Webhook unset"}
              </Badge>
            )}
          </CardHeader>
          <div className="space-y-3 p-4 text-xs">
            <label className="flex items-center justify-between text-fg-muted">
              <span>Welcome-back digest issue (not yet supported)</span>
              <input
                type="checkbox"
                checked={false}
                disabled
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">Digest webhook notification</span>
              <input
                type="checkbox"
                checked={mockMode ? session.digestEmailEnabled : prefs.digestWebhookEnabled}
                disabled={mutating}
                onChange={(e) => void handlePrefChange({ digestWebhookEnabled: e.target.checked })}
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">Incident webhook alerts</span>
              <input
                type="checkbox"
                checked={mockMode ? session.snsAlertsEnabled : prefs.incidentWebhookEnabled}
                disabled={mutating}
                onChange={(e) => void handlePrefChange({ incidentWebhookEnabled: e.target.checked })}
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">Approval-required webhook alerts</span>
              <input
                type="checkbox"
                checked={prefs.approvalWebhookEnabled}
                disabled={mutating || mockMode}
                onChange={(e) => void handlePrefChange({ approvalWebhookEnabled: e.target.checked })}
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

        {!mockMode && (
          <Card>
            <CardHeader>
              <span>Incident control</span>
              <Badge tone={(activeIncident?.level ?? 0) > 0 ? "danger" : "open"}>
                Level {activeIncident?.level ?? 0}
              </Badge>
            </CardHeader>
            <div className="space-y-3 p-4 text-xs">
              <p className="text-fg-muted">
                {activeIncident?.trigger
                  ? `Active: ${activeIncident.trigger}`
                  : "Operating normally."}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  disabled={mutating}
                  onClick={() => void handleIncident(1, "Manual degraded mode")}
                >
                  Level 1 (Degraded)
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  disabled={mutating}
                  onClick={() => void handleIncident(2, "Manual safe mode")}
                >
                  Level 2 (Safe mode)
                </Button>
                <Button
                  size="sm"
                  disabled={mutating || !(activeIncident?.level ?? 0)}
                  onClick={() => void handleIncident(0, "Resolved from dashboard")}
                >
                  Clear (Level 0)
                </Button>
              </div>
            </div>
          </Card>
        )}

        {!mockMode && (
          <Card>
            <CardHeader>Digests ({digests.length}) & notifications ({deliveries.length})</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              {digests.length === 0 ? (
                <p className="text-fg-muted">No digests generated yet.</p>
              ) : (
                <ul className="space-y-1">
                  {digests.slice(0, 5).map((d, i) => (
                    <li key={`${d.session_id ?? "d"}-${i}`} className="font-mono text-fg-muted">
                      {d.session_id} · {d.status ?? "done"} · {d.event_count ?? 0} event(s)
                    </li>
                  ))}
                </ul>
              )}
              {deliveries.length > 0 && (
                <ul className="border-t border-border-muted pt-2 space-y-1">
                  {deliveries.slice(0, 5).map((n) => (
                    <li key={n.id} className="text-fg-muted">
                      {n.eventKind} ({n.channel}) · {n.status} · attempts {n.attempts}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </Card>
        )}
      </div>
    </div>
  );
}
