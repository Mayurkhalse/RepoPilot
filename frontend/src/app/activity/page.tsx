"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Activity, Search } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import { ActivityTimeline } from "@/components/shared/StatusWidgets";
import type { ActivityEvent } from "@/types/repopilot";

export default function ActivityPage() {
  const { selectedRepo, globalSearch } = useRepoPilot();
  const [events, setEvents] = useState<ActivityEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [outcomeFilter, setOutcomeFilter] = useState("all");

  useEffect(() => {
    let active = true;
    setLoading(true);
    repoPilotApi
      .listActivity(selectedRepo.repoId)
      .then((rows) => {
        if (active) setEvents(rows);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedRepo.repoId]);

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

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-fg">Activity</h1>
        <p className="text-xs text-fg-muted">
          Chronological audit trail of webhooks, classifications, policy decisions, and executed actions.
        </p>
      </div>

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
          <option value="webhook_received">Webhook received</option>
          <option value="issue_classified">Issue classified</option>
          <option value="pr_analyzed">PR analyzed</option>
          <option value="policy_evaluation">Policy evaluation</option>
          <option value="action_executed">Action executed</option>
          <option value="action_rejected">Action rejected</option>
          <option value="merge_performed">Merge performed</option>
          <option value="incident_activated">Incident activated</option>
          <option value="session_changed">Session changed</option>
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
          <span>{filtered.length} event(s)</span>
        </CardHeader>
        {loading ? (
          <div className="space-y-3 p-4">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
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
