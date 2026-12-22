"use client";

import React from "react";
import {
  AlertTriangle,
  CheckCircle2,
  GitMerge,
  GitPullRequest,
  ShieldAlert,
  ShieldCheck,
  XCircle,
  Clock,
  Activity,
  Bot,
  Webhook,
  Sliders,
} from "lucide-react";
import { Badge, Card, CardHeader } from "@/components/ui/primitives";
import { formatRelativeTime } from "@/lib/utils/format";
import type {
  ActivityEvent,
  Decision,
  EvidenceStatus,
  RiskLevel,
  Verdict,
} from "@/types/repopilot";

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  if (verdict === "clean") return <Badge tone="open">clean</Badge>;
  if (verdict === "suspicious") return <Badge tone="attention">suspicious</Badge>;
  return <Badge tone="danger">blocked</Badge>;
}

export function RiskIndicator({ level }: { level: RiskLevel }) {
  if (level === "low") {
    return (
      <Badge tone="open">
        <ShieldCheck className="h-3 w-3" /> Low risk
      </Badge>
    );
  }
  if (level === "medium") {
    return (
      <Badge tone="attention">
        <AlertTriangle className="h-3 w-3" /> Medium risk
      </Badge>
    );
  }
  return (
    <Badge tone="danger">
      <ShieldAlert className="h-3 w-3" /> High risk
    </Badge>
  );
}

export function CIStatusBadge({ status }: { status: EvidenceStatus }) {
  if (status === "pass") {
    return (
      <Badge tone="open">
        <CheckCircle2 className="h-3 w-3" /> CI passing
      </Badge>
    );
  }
  if (status === "fail" || status === "error") {
    return (
      <Badge tone="danger">
        <XCircle className="h-3 w-3" /> CI {status}
      </Badge>
    );
  }
  return (
    <Badge tone="neutral">
      <Clock className="h-3 w-3" /> CI skipped
    </Badge>
  );
}

export function PolicyDecisionPanel({
  decision,
  title = "Authoritative policy decision",
}: {
  decision: Decision;
  title?: string;
}) {
  return (
    <Card>
      <CardHeader>
        <span className="flex items-center gap-1.5">
          {decision.allowed ? (
            <ShieldCheck className="h-4 w-4 text-open" />
          ) : (
            <ShieldAlert className="h-4 w-4 text-danger" />
          )}
          {title}
        </span>
        <Badge tone={decision.allowed ? "open" : "danger"}>
          {decision.allowed ? "Allowed" : "Denied"}
        </Badge>
      </CardHeader>
      <div className="space-y-2 p-4 text-xs">
        <p className="text-fg">{decision.reason}</p>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-fg-muted">
          <span>
            Rule: <code className="rounded bg-canvas-inset px-1.5 py-0.5 font-mono text-[11px]">{decision.rule}</code>
          </span>
          <span>Evaluated {formatRelativeTime(decision.evaluatedAt)}</span>
        </div>
      </div>
    </Card>
  );
}

function eventIcon(type: ActivityEvent["eventType"]) {
  switch (type) {
    case "webhook_received":
    case "item_opened":
      return <Webhook className="h-3.5 w-3.5 text-fg-muted" />;
    case "issue_classified":
    case "pr_analyzed":
    case "classified":
    case "guard_screened":
      return <Bot className="h-3.5 w-3.5 text-accent" />;
    case "merge_performed":
    case "merged_by_agent":
      return <GitMerge className="h-3.5 w-3.5 text-merged" />;
    case "incident_activated":
    case "incident_declared":
    case "guard_blocked":
    case "vetoed":
      return <ShieldAlert className="h-3.5 w-3.5 text-danger" />;
    case "session_changed":
    case "session_started":
    case "session_ended":
      return <Sliders className="h-3.5 w-3.5 text-accent" />;
    case "action_rejected":
    case "reply_blocked":
    case "merge_refused":
      return <AlertTriangle className="h-3.5 w-3.5 text-attention" />;
    case "policy_evaluation":
    case "verification_finished":
      return <GitPullRequest className="h-3.5 w-3.5 text-fg-muted" />;
    default:
      return <Activity className="h-3.5 w-3.5 text-open" />;
  }
}

export function ActivityTimeline({ events }: { events: ActivityEvent[] }) {
  return (
    <ol className="divide-y divide-border-muted">
      {events.map((ev) => (
        <li key={ev.id} className="flex items-start gap-3 px-4 py-3 text-xs hover:bg-canvas-subtle/60">
          <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-border bg-canvas-subtle">
            {eventIcon(ev.eventType)}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-fg">{ev.summary}</span>
              {ev.target && (
                <code className="rounded bg-canvas-inset px-1.5 py-0.5 font-mono text-[11px] text-fg-muted">
                  {ev.target}
                </code>
              )}
              <Badge
                tone={
                  ev.outcome === "allowed"
                    ? "open"
                    : ev.outcome === "denied" || ev.outcome === "error"
                      ? "danger"
                      : ev.outcome === "quarantined"
                        ? "attention"
                        : "neutral"
                }
              >
                {ev.outcome}
              </Badge>
            </div>
            <p className="mt-0.5 text-fg-muted">{ev.details}</p>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-fg-subtle">
              <span>{ev.actor}</span>
              <span>{formatRelativeTime(ev.timestamp)}</span>
              <span className="font-mono">{ev.correlationId}</span>
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
}
