"use client";

import React from "react";
import { Lock, ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { Badge, Button, Card, CardHeader } from "@/components/ui/primitives";
import { formatTimestamp } from "@/lib/utils/format";

export default function SettingsPage() {
  const { repos, selectedRepo, setSelectedRepoId, sessions, updateSessionLocal } = useRepoPilot();
  const session = sessions[selectedRepo.repoId]!;

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-fg">Settings</h1>
        <p className="text-xs text-fg-muted">
          Repository connection, holiday session info, and safe configuration status. Secrets, keys, and tokens are never exposed in the browser.
        </p>
      </div>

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
              <dt className="text-fg-muted">Mock toggle</dt>
              <dd>
                <Button
                  size="sm"
                  onClick={() =>
                    updateSessionLocal(selectedRepo.repoId, { active: !session.active })
                  }
                >
                  {session.active ? "Pause (mock)" : "Activate (mock)"}
                </Button>
              </dd>
            </div>
          </dl>
        </Card>

        <Card>
          <CardHeader>Notification preferences (mock)</CardHeader>
          <div className="space-y-3 p-4 text-xs">
            <label className="flex items-center justify-between">
              <span className="text-fg">Welcome-back digest issue</span>
              <input
                type="checkbox"
                checked={session.digestIssueEnabled}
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
                onChange={(e) =>
                  updateSessionLocal(selectedRepo.repoId, {
                    digestEmailEnabled: e.target.checked,
                  })
                }
              />
            </label>
            <label className="flex items-center justify-between">
              <span className="text-fg">SNS alarm alerts</span>
              <input
                type="checkbox"
                checked={session.snsAlertsEnabled}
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
                  {session.githubAppKeyConfigured ? "Stored in Secrets Manager" : "Not configured"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Bedrock text model</dt>
              <dd>
                <Badge tone={session.bedrockModelConfigured ? "open" : "attention"}>
                  {session.bedrockModelConfigured ? "Configured" : "Pending AWS deploy"}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between px-4 py-2.5">
              <dt className="text-fg-muted">Bedrock embedding model</dt>
              <dd>
                <Badge tone={session.embeddingModelConfigured ? "open" : "attention"}>
                  {session.embeddingModelConfigured ? "Configured" : "Pending AWS deploy"}
                </Badge>
              </dd>
            </div>
          </dl>
        </Card>
      </div>
    </div>
  );
}
