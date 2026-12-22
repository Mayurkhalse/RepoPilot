"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CircleDot,
  GitPullRequest,
  ShieldAlert,
  ShieldCheck,
  Clock,
  ArrowRight,
} from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import { ActivityTimeline } from "@/components/shared/StatusWidgets";
import { formatRelativeTime } from "@/lib/utils/format";
import type { ActivityEvent } from "@/types/repopilot";

export default function OverviewPage() {
  const { selectedRepo, quarantineItems, mockMode, authLoading, authUser, loginUrl } = useRepoPilot();
  const [activity, setActivity] = useState<ActivityEvent[]>([]);
  const [liveQuarantineCount, setLiveQuarantineCount] = useState<number>(0);
  const [pendingApprovalsCount, setPendingApprovalsCount] = useState<number>(0);
  const [queueHealth, setQueueHealth] = useState<{
    available: boolean;
    pending: number;
    running: number;
    done: number;
    dead: number;
  } | null>(null);
  const [workerRunning, setWorkerRunning] = useState<boolean>(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!selectedRepo.repoId) {
      setActivity([]);
      setLiveQuarantineCount(0);
      setPendingApprovalsCount(0);
      setQueueHealth(null);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    Promise.all([
      repoPilotApi.listActivity(selectedRepo.repoId),
      repoPilotApi.listQuarantine(selectedRepo.repoId),
      mockMode
        ? Promise.resolve(null)
        : repoPilotApi.getRepoStatus(selectedRepo.repoId).catch(() => null),
      mockMode
        ? Promise.resolve(null)
        : repoPilotApi.listApprovals(selectedRepo.repoId).catch(() => null),
    ])
      .then(([rows, qRows, st, appRes]) => {
        if (active) {
          setActivity(rows);
          setLiveQuarantineCount(
            qRows.filter((q) => q.status === "pending" || q.status === "hard_blocked").length
          );
          if (st) {
            setQueueHealth(st.queue);
            setWorkerRunning(st.workerRunning);
          }
          if (appRes) {
            setPendingApprovalsCount(appRes.total);
          }
        }
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load activity");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mockMode, selectedRepo.repoId]);

  const quarantineCount = mockMode
    ? quarantineItems.filter(
        (q) =>
          q.repoId === selectedRepo.repoId && (q.status === "pending" || q.status === "hard_blocked")
      ).length
    : liveQuarantineCount;
  const securityEvents = activity.filter(
    (e) => e.outcome === "denied" || e.outcome === "quarantined" || e.outcome === "error"
  );

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view your repositories"
        description="Authenticate with GitHub to load live repository status and activity."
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

  return (
    <div className="space-y-5">
      {/* Repository Header */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-lg font-semibold text-fg">{selectedRepo.fullName}</h1>
            <Badge tone={selectedRepo.connectionStatus === "connected" ? "open" : "danger"}>
              {selectedRepo.connectionStatus}
            </Badge>
            <Badge tone={selectedRepo.holidayModeActive ? "accent" : "neutral"}>
              {selectedRepo.holidayModeActive
                ? `Holiday mode on${selectedRepo.backOn ? ` · back ${selectedRepo.backOn}` : ""}`
                : "Holiday mode off"}
            </Badge>
            {selectedRepo.incidentLevel > 0 && (
              <Badge tone="danger">
                <AlertTriangle className="h-3 w-3" /> Incident level {selectedRepo.incidentLevel}
              </Badge>
            )}
          </div>
          <p className="mt-1 text-xs text-fg-muted">
            Default branch <code className="rounded bg-canvas-inset px-1 font-mono">{selectedRepo.defaultBranch}</code>
            {" · "}Mode: <code className="rounded bg-canvas-inset px-1 font-mono">{selectedRepo.automationMode}</code>
            {" · "}Last webhook {formatRelativeTime(selectedRepo.lastWebhookAt)}
          </p>
        </div>

        <Link
          href="/policies"
          className="inline-flex items-center gap-1 rounded-md border border-border bg-canvas-subtle px-3 py-1.5 text-xs font-medium text-fg hover:bg-canvas-inset"
        >
          Manage policies <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      </div>

      {/* Compact Metrics */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Link href="/issues" className="rounded-md border border-border bg-canvas p-3.5 hover:border-fg-muted">
          <div className="flex items-center justify-between text-xs text-fg-muted">
            <span>Open issues</span>
            <CircleDot className="h-4 w-4 text-open" />
          </div>
          <p className="mt-1.5 text-2xl font-semibold text-fg">{selectedRepo.openIssuesCount}</p>
        </Link>

        <Link href="/pull-requests" className="rounded-md border border-border bg-canvas p-3.5 hover:border-fg-muted">
          <div className="flex items-center justify-between text-xs text-fg-muted">
            <span>Open pull requests</span>
            <GitPullRequest className="h-4 w-4 text-accent" />
          </div>
          <p className="mt-1.5 text-2xl font-semibold text-fg">{selectedRepo.openPrsCount}</p>
        </Link>

        <Link href="/pull-requests" className="rounded-md border border-border bg-canvas p-3.5 hover:border-fg-muted">
          <div className="flex items-center justify-between text-xs text-fg-muted">
            <span>Pending approvals</span>
            <Clock className="h-4 w-4 text-attention" />
          </div>
          <p className="mt-1.5 text-2xl font-semibold text-fg">
            {mockMode ? selectedRepo.pendingApprovalsCount : pendingApprovalsCount}
          </p>
        </Link>

        <Link href="/quarantine" className="rounded-md border border-border bg-canvas p-3.5 hover:border-fg-muted">
          <div className="flex items-center justify-between text-xs text-fg-muted">
            <span>Quarantined actions</span>
            <ShieldAlert className="h-4 w-4 text-danger" />
          </div>
          <p className="mt-1.5 text-2xl font-semibold text-fg">{quarantineCount}</p>
        </Link>
      </div>

      {/* Main Split */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <Card>
            <CardHeader>
              <span>Recent activity</span>
              <Link href="/activity" className="text-xs font-normal text-accent hover:underline">
                View all
              </Link>
            </CardHeader>
            {loading ? (
              <div className="space-y-3 p-4">
                <Skeleton className="h-12 w-full" />
                <Skeleton className="h-12 w-full" />
                <Skeleton className="h-12 w-full" />
              </div>
            ) : error ? (
              <div className="p-4 text-xs text-danger">{error}</div>
            ) : activity.length === 0 ? (
              <div className="p-4">
                <EmptyState
                  title="No activity recorded"
                  description="Events will appear here once webhook deliveries are processed for this repository."
                />
              </div>
            ) : (
              <ActivityTimeline events={activity.slice(0, 6)} />
            )}
          </Card>
        </div>

        <div className="space-y-4">
          <Card>
            <CardHeader>
              <span className="flex items-center gap-1.5">
                <ShieldCheck className="h-4 w-4 text-open" /> Automation status
              </span>
            </CardHeader>
            <dl className="divide-y divide-border-muted text-xs">
              <div className="flex items-center justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Operating level</dt>
                <dd className="font-medium text-fg">
                  {selectedRepo.incidentLevel === 0 ? "0 · Normal" : `${selectedRepo.incidentLevel} · Restricted`}
                </dd>
              </div>
              <div className="flex items-center justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Agent write access</dt>
                <dd>
                  <Badge tone="open">Disabled (read-only)</Badge>
                </dd>
              </div>
              <div className="flex items-center justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Merge gate</dt>
                <dd className="font-medium text-fg">Explicit approval</dd>
              </div>
              <div className="flex items-center justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Installation ID</dt>
                <dd className="font-mono text-fg">{selectedRepo.installationId}</dd>
              </div>
              {queueHealth && (
                <>
                  <div className="flex items-center justify-between px-4 py-2.5">
                    <dt className="text-fg-muted">Worker</dt>
                    <dd>
                      <Badge tone={workerRunning ? "open" : "attention"}>
                        {workerRunning ? "Running" : "Stopped"}
                      </Badge>
                    </dd>
                  </div>
                  <div className="flex items-center justify-between px-4 py-2.5">
                    <dt className="text-fg-muted">Queue (p/r/d/dlq)</dt>
                    <dd className="font-mono text-fg">
                      {queueHealth.pending}/{queueHealth.running}/{queueHealth.done}/
                      {queueHealth.dead}
                    </dd>
                  </div>
                </>
              )}
            </dl>
          </Card>

          <Card>
            <CardHeader>
              <span>Recent policy & security events</span>
            </CardHeader>
            {securityEvents.length === 0 ? (
              <p className="p-4 text-xs text-fg-muted">No policy denials or incidents recorded.</p>
            ) : (
              <ul className="divide-y divide-border-muted text-xs">
                {securityEvents.slice(0, 4).map((ev) => (
                  <li key={ev.id} className="px-4 py-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium text-fg">{ev.summary}</span>
                      <Badge tone={ev.outcome === "quarantined" ? "attention" : "danger"}>
                        {ev.outcome}
                      </Badge>
                    </div>
                    <p className="mt-0.5 text-[11px] text-fg-subtle">
                      {formatRelativeTime(ev.timestamp)}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}
