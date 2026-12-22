"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Activity, Search } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import { ActivityTimeline } from "@/components/shared/StatusWidgets";
import type { ActivityEvent } from "@/types/repopilot";

export default function ActivityPage() {
  const { selectedRepo, globalSearch, mockMode, authLoading, authUser, loginUrl } = useRepoPilot();
  const [events, setEvents] = useState<ActivityEvent[]>([]);
  const [jobs, setJobs] = useState<
    Array<{
      id: number;
      groupKey: string;
      status: string;
      attempts: number;
      maxAttempts: number;
      lastError: string | null;
      createdAt: string;
      updatedAt: string;
      eventName: string;
    }>
  >([]);
  const [tab, setTab] = useState<"events" | "jobs">("events");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [outcomeFilter, setOutcomeFilter] = useState("all");

  useEffect(() => {
    if (!selectedRepo.repoId) {
      setEvents([]);
      setJobs([]);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    Promise.all([
      repoPilotApi.listActivity(selectedRepo.repoId),
      mockMode
        ? Promise.resolve({ jobs: [] })
        : repoPilotApi.listRepoJobs(selectedRepo.repoId).catch(() => ({ jobs: [] })),
    ])
      .then(([rows, jobRes]) => {
        if (active) {
          setEvents(rows);
          setJobs(jobRes.jobs);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setEvents([]);
          setError(err instanceof Error ? err.message : "Failed to load activity");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mockMode, selectedRepo.repoId]);

  const filtered = useMemo(() => {
    const q = (search || globalSearch).trim().toLowerCase();
    return events.filter((e) => {
      if (typeFilter !== "all" && e.eventType !== typeFilter) return false;
      if (outcomeFilter !== "all" && e.outcome !== outcomeFilter) return false;
      if (
        q &&
        !`${e.summary} ${e.details} ${e.actor} ${e.correlationId} ${e.target ?? ""}`
          .toLowerCase()
          .includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [events, typeFilter, outcomeFilter, search, globalSearch]);

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view activity"
        description="Authenticate with GitHub to inspect repository audit events."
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
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-fg">Activity</h1>
        <p className="text-xs text-fg-muted">
          Chronological audit trail of webhooks, classifications, policy decisions, and executed actions.
        </p>
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by actor, target, correlation ID…"
            className="w-full rounded-md border border-border bg-canvas py-1.5 pl-8 pr-2.5 text-xs text-fg placeholder:text-fg-subtle"
          />
        </div>
        <select
          aria-label="Filter by event type"
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All event types</option>
          <option value="session_started">Session started</option>
          <option value="session_ended">Session ended</option>
          <option value="item_opened">Item opened</option>
          <option value="guard_screened">Guard screened</option>
          <option value="guard_blocked">Guard blocked</option>
          <option value="classified">Classified</option>
          <option value="reply_posted">Reply posted</option>
          <option value="verification_finished">Verification finished</option>
          <option value="vetoed">Vetoed</option>
          <option value="incident_declared">Incident declared</option>
          <option value="feedback_quarantine_released">Quarantine decision</option>
        </select>
        <select
          aria-label="Filter by outcome"
          value={outcomeFilter}
          onChange={(e) => setOutcomeFilter(e.target.value)}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All outcomes</option>
          <option value="allowed">Allowed</option>
          <option value="denied">Denied</option>
          <option value="quarantined">Quarantined</option>
          <option value="error">Error</option>
          <option value="info">Info</option>
        </select>
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center gap-4 text-xs">
            <button
              type="button"
              onClick={() => setTab("events")}
              className={
                tab === "events" ? "font-semibold text-fg" : "font-normal text-fg-muted hover:text-fg"
              }
            >
              Audit events ({filtered.length})
            </button>
            {!mockMode && (
              <button
                type="button"
                onClick={() => setTab("jobs")}
                className={
                  tab === "jobs" ? "font-semibold text-fg" : "font-normal text-fg-muted hover:text-fg"
                }
              >
                Worker jobs & DLQ ({jobs.length})
              </button>
            )}
          </div>
        </CardHeader>
        {loading ? (
          <div className="space-y-3 p-4">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
        ) : tab === "jobs" ? (
          jobs.length === 0 ? (
            <div className="p-4">
              <EmptyState
                icon={<Activity className="h-6 w-6" />}
                title="No jobs recorded"
                description="Durable PostgreSQL jobs for this repository will appear here."
              />
            </div>
          ) : (
            <ul className="divide-y divide-border-muted text-xs">
              {jobs.map((j) => (
                <li key={j.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
                  <div>
                    <p className="font-mono text-fg">
                      #{j.id} · {j.eventName || "event"} · {j.groupKey}
                    </p>
                    <p className="text-[11px] text-fg-subtle">
                      attempts {j.attempts}/{j.maxAttempts}
                      {j.lastError ? ` · error: ${j.lastError}` : ""}
                    </p>
                  </div>
                  <span className="rounded-full bg-canvas-inset px-2 py-0.5 font-medium text-fg">
                    {j.status}
                  </span>
                </li>
              ))}
            </ul>
          )
        ) : filtered.length === 0 ? (
          <div className="p-4">
            <EmptyState
              icon={<Activity className="h-6 w-6" />}
              title="No matching activity"
              description="Try broadening your search or filters."
            />
          </div>
        ) : (
          <ActivityTimeline events={filtered} />
        )}
      </Card>
    </div>
  );
}
