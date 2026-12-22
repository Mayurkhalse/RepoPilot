"use client";

import React, { useEffect, useMemo, useState } from "react";
import { Bot, CheckCircle2, CircleDot, Clock, Search, X } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Card, CardHeader, EmptyState, Pagination, Skeleton } from "@/components/ui/primitives";
import { PolicyDecisionPanel, VerdictBadge } from "@/components/shared/StatusWidgets";
import { formatRelativeTime } from "@/lib/utils/format";
import type { IssueItem } from "@/types/repopilot";

const PAGE_SIZE = 10;

export default function IssuesPage() {
  const { selectedRepo, globalSearch, mockMode, authLoading, authUser, loginUrl } = useRepoPilot();
  const [issues, setIssues] = useState<IssueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"open" | "closed">("open");
  const [search, setSearch] = useState("");
  const [priorityFilter, setPriorityFilter] = useState("all");
  const [labelFilter, setLabelFilter] = useState("all");
  const [page, setPage] = useState(1);
  const [selectedIssue, setSelectedIssue] = useState<IssueItem | null>(null);

  useEffect(() => {
    if (!selectedRepo.repoId) {
      setIssues([]);
      setSelectedIssue(null);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    setSelectedIssue(null);
    repoPilotApi
      .listIssues(selectedRepo.repoId)
      .then((rows) => {
        if (active) setIssues(rows);
      })
      .catch((err: unknown) => {
        if (active) {
          setIssues([]);
          setError(err instanceof Error ? err.message : "Failed to load issues");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedRepo.repoId]);

  const allLabels = useMemo(
    () => Array.from(new Set(issues.flatMap((i) => i.labels))).sort(),
    [issues]
  );

  const filtered = useMemo(() => {
    const q = (search || globalSearch).trim().toLowerCase();
    return issues.filter((i) => {
      if (i.state !== tab) return false;
      if (priorityFilter !== "all" && i.priority !== priorityFilter) return false;
      if (labelFilter !== "all" && !i.labels.includes(labelFilter)) return false;
      if (
        q &&
        !`${i.number} ${i.title} ${i.author} ${i.aiClassification}`.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [issues, tab, priorityFilter, labelFilter, search, globalSearch]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const paged = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view issues"
        description="Authenticate with GitHub to load repository issues."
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
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-fg">Issues</h1>
          <p className="text-xs text-fg-muted">
            AI suggestions are strictly separated from executed GitHub actions.
          </p>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
          <input
            type="search"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
            placeholder="Search issues by number, title, author…"
            className="w-full rounded-md border border-border bg-canvas py-1.5 pl-8 pr-2.5 text-xs text-fg placeholder:text-fg-subtle"
          />
        </div>
        <select
          aria-label="Filter by priority"
          value={priorityFilter}
          onChange={(e) => {
            setPriorityFilter(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All priorities</option>
          <option value="high">High priority</option>
          <option value="medium">Medium priority</option>
          <option value="low">Low priority</option>
        </select>
        <select
          aria-label="Filter by label"
          value={labelFilter}
          onChange={(e) => {
            setLabelFilter(e.target.value);
            setPage(1);
          }}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All labels</option>
          {allLabels.map((l) => (
            <option key={l} value={l}>
              {l}
            </option>
          ))}
        </select>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-5">
        <div className={selectedIssue ? "xl:col-span-3" : "xl:col-span-5"}>
          <Card>
            <CardHeader>
              <div className="flex items-center gap-4 text-xs">
                <button
                  type="button"
                  onClick={() => {
                    setTab("open");
                    setPage(1);
                  }}
                  className={tab === "open" ? "font-semibold text-fg" : "font-normal text-fg-muted hover:text-fg"}
                >
                  {issues.filter((i) => i.state === "open").length} Open
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setTab("closed");
                    setPage(1);
                  }}
                  className={tab === "closed" ? "font-semibold text-fg" : "font-normal text-fg-muted hover:text-fg"}
                >
                  {issues.filter((i) => i.state === "closed").length} Closed
                </button>
              </div>
              <span className="text-xs font-normal text-fg-muted">{filtered.length} shown</span>
            </CardHeader>

            {loading ? (
              <div className="space-y-2 p-4">
                <Skeleton className="h-14 w-full" />
                <Skeleton className="h-14 w-full" />
              </div>
            ) : paged.length === 0 ? (
              <div className="p-4">
                <EmptyState
                  icon={<CircleDot className="h-6 w-6" />}
                  title="No matching issues"
                  description="Adjust your search or filters to view issues for this repository."
                />
              </div>
            ) : (
              <ul className="divide-y divide-border-muted">
                {paged.map((iss) => (
                  <li key={iss.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedIssue(iss)}
                      className="flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-canvas-subtle"
                    >
                      <CircleDot
                        className={
                          iss.state === "open"
                            ? "mt-0.5 h-4 w-4 shrink-0 text-open"
                            : "mt-0.5 h-4 w-4 shrink-0 text-merged"
                        }
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-sm font-semibold text-fg">{iss.title}</span>
                          {iss.labels.map((label) => (
                            <Badge
                              key={label}
                              tone={
                                label === "rp:quarantined"
                                  ? "danger"
                                  : label.startsWith("rp:")
                                    ? "accent"
                                    : "neutral"
                              }
                            >
                              {label}
                            </Badge>
                          ))}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
                          <span>#{iss.number}</span>
                          <span>by {iss.author} ({iss.trustTier})</span>
                          <span>{formatRelativeTime(iss.createdAt)}</span>
                          <span>AI: <code className="font-mono text-[11px]">{iss.aiClassification}</code></span>
                          <Badge
                            tone={
                              iss.priority === "high"
                                ? "danger"
                                : iss.priority === "medium"
                                  ? "attention"
                                  : "neutral"
                            }
                          >
                            {iss.priority}
                          </Badge>
                          <VerdictBadge verdict={iss.guardVerdict} />
                        </div>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Pagination page={page} totalPages={totalPages} onChange={setPage} />
        </div>

        {selectedIssue && (
          <div className="space-y-4 xl:col-span-2">
            <Card>
              <CardHeader>
                <span className="truncate">
                  #{selectedIssue.number} · {selectedIssue.triageStatus}
                </span>
                <button
                  type="button"
                  onClick={() => setSelectedIssue(null)}
                  aria-label="Close issue detail"
                  className="text-fg-muted hover:text-fg"
                >
                  <X className="h-4 w-4" />
                </button>
              </CardHeader>
              <div className="space-y-3 p-4 text-xs">
                <h2 className="text-sm font-semibold text-fg">{selectedIssue.title}</h2>
                <p className="whitespace-pre-wrap text-fg-muted">{selectedIssue.body}</p>
                <div className="flex flex-wrap gap-1.5">
                  <Badge tone="accent">AI class: {selectedIssue.aiClassification}</Badge>
                  <VerdictBadge verdict={selectedIssue.guardVerdict} />
                  {selectedIssue.assignees.length > 0 && (
                    <Badge>Assignees: {selectedIssue.assignees.join(", ")}</Badge>
                  )}
                </div>
                {selectedIssue.suggestedReply && (
                  <div className="rounded-md border border-accent/30 bg-accent-subtle p-3">
                    <p className="flex items-center gap-1.5 font-semibold text-accent">
                      <Bot className="h-3.5 w-3.5" /> AI suggested reply (proposal)
                    </p>
                    <p className="mt-1 text-fg">{selectedIssue.suggestedReply}</p>
                    {selectedIssue.citedPaths.length > 0 && (
                      <p className="mt-1.5 text-[11px] text-fg-muted">
                        Cited: {selectedIssue.citedPaths.join(", ")}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </Card>

            <PolicyDecisionPanel decision={selectedIssue.policyDecision} />

            <Card>
              <CardHeader>Action history</CardHeader>
              {selectedIssue.actionHistory.length === 0 ? (
                <p className="p-4 text-xs text-fg-muted">No actions recorded yet.</p>
              ) : (
                <ul className="divide-y divide-border-muted text-xs">
                  {selectedIssue.actionHistory.map((act) => (
                    <li key={act.id} className="flex items-start justify-between gap-2 px-4 py-2.5">
                      <div>
                        <p className="font-medium text-fg">{act.summary}</p>
                        <p className="text-[11px] text-fg-subtle">
                          {act.kind} · {act.source}
                        </p>
                      </div>
                      <Badge tone={act.executed ? "open" : "attention"}>
                        {act.executed ? (
                          <>
                            <CheckCircle2 className="h-3 w-3" /> Executed
                          </>
                        ) : (
                          <>
                            <Clock className="h-3 w-3" /> Suggested
                          </>
                        )}
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        )}
      </div>
    </div>
  );
}
