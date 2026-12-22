"use client";

import React, { useEffect, useMemo, useState } from "react";
import { FileCode, GitMerge, GitPullRequest, Search, ShieldAlert, X } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Button, Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import {
  CIStatusBadge,
  PolicyDecisionPanel,
  RiskIndicator,
} from "@/components/shared/StatusWidgets";
import { formatRelativeTime, shortSha } from "@/lib/utils/format";
import type { PullRequestItem } from "@/types/repopilot";

export default function PullRequestsPage() {
  const { selectedRepo, globalSearch, mockMode, authLoading, authUser, loginUrl, pushToast } =
    useRepoPilot();
  const [prs, setPrs] = useState<PullRequestItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [search, setSearch] = useState("");
  const [riskFilter, setRiskFilter] = useState("all");
  const [stateFilter, setStateFilter] = useState("all");
  const [selectedPr, setSelectedPr] = useState<PullRequestItem | null>(null);

  const reloadPrs = async () => {
    if (!selectedRepo.repoId) return;
    const rows = await repoPilotApi.listPullRequests(selectedRepo.repoId);
    setPrs(rows);
    if (selectedPr) {
      const updated = rows.find((r) => r.number === selectedPr.number) ?? null;
      setSelectedPr(updated);
    }
  };

  async function handleApprove(pr: PullRequestItem) {
    if (mockMode) return;
    setActionBusy(true);
    setError(null);
    try {
      const res = await repoPilotApi.approvePr(selectedRepo.repoId, pr.number, pr.headSha);
      pushToast({
        tone: "success",
        title: `Approval recorded for PR #${pr.number}`,
        description: `SHA ${res.headSha.slice(0, 8)} (auto-merge remains disabled).`,
      });
      await reloadPrs();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Approval failed";
      setError(msg);
      pushToast({ tone: "danger", title: "Approval failed", description: msg });
    } finally {
      setActionBusy(false);
    }
  }

  async function handleVeto(pr: PullRequestItem) {
    if (mockMode) return;
    setActionBusy(true);
    setError(null);
    try {
      const res = await repoPilotApi.vetoPr(
        selectedRepo.repoId,
        pr.number,
        "Vetoed from dashboard"
      );
      pushToast({
        tone: "warning",
        title: `Veto recorded for PR #${pr.number}`,
        description: res.inFlightWarning ?? `${res.vetoedJobs ?? 0} pending job(s) vetoed.`,
      });
      await reloadPrs();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Veto failed";
      setError(msg);
      pushToast({ tone: "danger", title: "Veto failed", description: msg });
    } finally {
      setActionBusy(false);
    }
  }

  useEffect(() => {
    if (!selectedRepo.repoId) {
      setPrs([]);
      setSelectedPr(null);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    setSelectedPr(null);
    repoPilotApi
      .listPullRequests(selectedRepo.repoId)
      .then((rows) => {
        if (active) setPrs(rows);
      })
      .catch((err: unknown) => {
        if (active) {
          setPrs([]);
          setError(err instanceof Error ? err.message : "Failed to load pull requests");
        }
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
    return prs.filter((p) => {
      if (riskFilter !== "all" && p.riskLevel !== riskFilter) return false;
      if (stateFilter !== "all" && p.state !== stateFilter) return false;
      if (q && !`${p.number} ${p.title} ${p.author} ${p.prType}`.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [prs, riskFilter, stateFilter, search, globalSearch]);

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view pull requests"
        description="Authenticate with GitHub to load repository pull requests."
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
        <h1 className="text-lg font-semibold text-fg">Pull requests</h1>
        <p className="text-xs text-fg-muted">
          Merge eligibility is driven strictly by the authoritative backend policy decision, never by AI recommendations.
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
            placeholder="Search pull requests…"
            className="w-full rounded-md border border-border bg-canvas py-1.5 pl-8 pr-2.5 text-xs text-fg placeholder:text-fg-subtle"
          />
        </div>
        <select
          aria-label="Filter by state"
          value={stateFilter}
          onChange={(e) => setStateFilter(e.target.value)}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All states</option>
          <option value="open">Open</option>
          <option value="merged">Merged</option>
          <option value="closed">Closed</option>
        </select>
        <select
          aria-label="Filter by risk"
          value={riskFilter}
          onChange={(e) => setRiskFilter(e.target.value)}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
        >
          <option value="all">All risk levels</option>
          <option value="high">High risk</option>
          <option value="medium">Medium risk</option>
          <option value="low">Low risk</option>
        </select>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-5">
        <div className={selectedPr ? "xl:col-span-3" : "xl:col-span-5"}>
          <Card>
            <CardHeader>
              <span>{filtered.length} pull request(s)</span>
            </CardHeader>
            {loading ? (
              <div className="space-y-2 p-4">
                <Skeleton className="h-16 w-full" />
                <Skeleton className="h-16 w-full" />
              </div>
            ) : filtered.length === 0 ? (
              <div className="p-4">
                <EmptyState
                  icon={<GitPullRequest className="h-6 w-6" />}
                  title="No pull requests match"
                  description="Try clearing your search or risk filter."
                />
              </div>
            ) : (
              <ul className="divide-y divide-border-muted">
                {filtered.map((pr) => (
                  <li key={pr.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedPr(pr)}
                      className="flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-canvas-subtle"
                    >
                      {pr.state === "merged" ? (
                        <GitMerge className="mt-0.5 h-4 w-4 shrink-0 text-merged" />
                      ) : (
                        <GitPullRequest className="mt-0.5 h-4 w-4 shrink-0 text-open" />
                      )}
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-fg">{pr.title}</span>
                          <Badge tone={pr.policyDecision.allowed ? "open" : "danger"}>
                            {pr.policyDecision.allowed ? "Policy: Eligible" : "Policy: Blocked"}
                          </Badge>
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
                          <span>#{pr.number}</span>
                          <span>
                            {pr.sourceBranch} → {pr.targetBranch}
                          </span>
                          <span>{pr.files.length} file(s)</span>
                          <CIStatusBadge status={pr.ciStatus} />
                          <RiskIndicator level={pr.riskLevel} />
                          <Badge>{pr.prType}</Badge>
                          <span>{formatRelativeTime(pr.updatedAt)}</span>
                        </div>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        {selectedPr && (
          <div className="space-y-4 xl:col-span-2">
            <Card>
              <CardHeader>
                <span>PR #{selectedPr.number}</span>
                <button
                  type="button"
                  onClick={() => setSelectedPr(null)}
                  aria-label="Close pull request detail"
                  className="text-fg-muted hover:text-fg"
                >
                  <X className="h-4 w-4" />
                </button>
              </CardHeader>
              <div className="space-y-3 p-4 text-xs">
                <h2 className="text-sm font-semibold text-fg">{selectedPr.title}</h2>
                <p className="text-fg-muted">{selectedPr.body}</p>
                <div className="flex flex-wrap gap-1.5">
                  <Badge>{selectedPr.prType} · {selectedPr.sizeTier}</Badge>
                  <Badge>Review: {selectedPr.reviewStatus}</Badge>
                  <Badge>HEAD: {shortSha(selectedPr.headSha)}</Badge>
                </div>
                <div className="rounded-md border border-border bg-canvas-subtle p-3">
                  <p className="font-semibold text-fg">AI summary (advisory only)</p>
                  <p className="mt-1 text-fg-muted">{selectedPr.aiSummary}</p>
                  <p className="mt-1.5 text-[11px] text-fg-subtle">
                    Note: {selectedPr.aiRecommendedAction}
                  </p>
                </div>
                {selectedPr.riskFlags.length > 0 && (
                  <div className="space-y-1">
                    <p className="flex items-center gap-1 font-semibold text-danger">
                      <ShieldAlert className="h-3.5 w-3.5" /> Risk flags
                    </p>
                    <div className="flex flex-wrap gap-1">
                      {selectedPr.riskFlags.map((flag) => (
                        <Badge key={flag} tone="danger">
                          {flag}
                        </Badge>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </Card>

                <PolicyDecisionPanel
                  decision={selectedPr.policyDecision}
                  title="Authoritative merge eligibility"
                />

                {!mockMode && (
                  <Card>
                    <CardHeader>Maintainer actions</CardHeader>
                    <div className="space-y-2 p-4 text-xs">
                      <p className="text-fg-muted">
                        Approvals are bound to exact HEAD SHA{" "}
                        <code className="rounded bg-canvas-inset px-1 font-mono">
                          {shortSha(selectedPr.headSha)}
                        </code>
                        . Merge execution stays disabled in this deployment.
                      </p>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={actionBusy || !selectedPr.headSha}
                          onClick={() => void handleApprove(selectedPr)}
                        >
                          {actionBusy ? "Working…" : "Approve SHA"}
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          disabled={actionBusy}
                          onClick={() => void handleVeto(selectedPr)}
                        >
                          {actionBusy ? "Working…" : "Veto PR"}
                        </Button>
                      </div>
                      {selectedPr.approvals && selectedPr.approvals.length > 0 && (
                        <div className="border-t border-border-muted pt-2">
                          <p className="font-semibold text-fg">Recorded approvals</p>
                          <ul className="mt-1 space-y-1 text-fg-muted">
                            {selectedPr.approvals.map((a, idx) => (
                              <li key={`${a.user ?? "u"}-${idx}`}>
                                <strong>{a.user ?? "unknown"}</strong> ·{" "}
                                <code className="font-mono">{shortSha(a.headSha ?? "")}</code>
                                {a.approvedAt ? ` · ${formatRelativeTime(a.approvedAt)}` : ""}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  </Card>
                )}

            <Card>
              <CardHeader>Changed files & CI checks</CardHeader>
              <ul className="divide-y divide-border-muted text-xs">
                {selectedPr.files.map((f) => (
                  <li key={f.filename} className="flex items-center justify-between gap-2 px-4 py-2">
                    <span className="flex min-w-0 items-center gap-1.5 font-mono text-[11px]">
                      <FileCode className="h-3.5 w-3.5 shrink-0 text-fg-muted" />
                      <span className="truncate">{f.filename}</span>
                      {f.protected && <Badge tone="danger">protected</Badge>}
                    </span>
                    <span className="shrink-0 font-mono text-[11px]">
                      <span className="text-open">+{f.additions}</span>{" "}
                      <span className="text-danger">-{f.deletions}</span>
                    </span>
                  </li>
                ))}
                {selectedPr.checks.map((c) => (
                  <li key={c.name} className="flex items-center justify-between gap-2 bg-canvas-subtle/50 px-4 py-2">
                    <span className="text-fg">{c.name}</span>
                    <CIStatusBadge status={c.status} />
                  </li>
                ))}
              </ul>
            </Card>
          </div>
        )}
      </div>
    </div>
  );
}
