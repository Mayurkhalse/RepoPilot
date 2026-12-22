"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";
import { MergeExecutorPanel } from "@/components/intelligence/MergeExecutorPanel";

type TabKey = "architecture" | "health" | "sandbox" | "postmerge" | "mergeexec";

const PAGE_SIZE = 10;
const MAX_POLL_TICKS = 12;

export default function IntelligencePage() {
  const { selectedRepo, mockMode, authLoading, authUser, loginUrl } = useRepoPilot();
  const [tab, setTab] = useState<TabKey>("architecture");
  const [loading, setLoading] = useState(!mockMode);
  const [error, setError] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [submittingScan, setSubmittingScan] = useState(false);

  // L-2: Independent pagination offsets for sandbox runs, generated tests, and post-merge events.
  const [sandboxOffset, setSandboxOffset] = useState(0);
  const [genTestsOffset, setGenTestsOffset] = useState(0);
  const [postMergeOffset, setPostMergeOffset] = useState(0);

  const [arch, setArch] = useState<{
    nodeCount: number;
    fileCount: number;
    edgeCount: number;
    cycles: string[][];
    hotspots: Array<{ path: string; inDegree: number; outDegree: number; totalCoupling: number }>;
  } | null>(null);
  const [docs, setDocs] = useState<{
    filesScanned: number;
    totalPublicSymbols: number;
    documentedSymbols: number;
    documentationCoverageRatio: number | null;
    findings: Array<{ path: string; line: number; symbol: string; kind: string }>;
  } | null>(null);
  const [health, setHealth] = useState<{
    summary: string;
    warnings: string[];
    metrics: Record<string, number | null>;
  } | null>(null);
  const [contributors, setContributors] = useState<{
    note: string;
    collaborators: Array<{
      login: string;
      prsAuthored: number;
      approvalsRecorded: number;
      issuesAuthored: number;
    }>;
  } | null>(null);
  const [langs, setLangs] = useState<{
    detected: string[];
    adapters: Array<{ language: string; checks: string[] }>;
    forges: Record<string, { status: string; liveVerified: boolean }>;
  } | null>(null);
  const [sandboxRuns, setSandboxRuns] = useState<
    Array<{ id: string; language: string; command: string; status: string; durationMs: number }>
  >([]);
  const [sandboxTotal, setSandboxTotal] = useState(0);
  const [genTests, setGenTests] = useState<
    Array<{
      id: string;
      filePath: string;
      status: string;
      rationale: string;
      syntaxValidatedOnly?: boolean;
    }>
  >([]);
  const [genTestsTotal, setGenTestsTotal] = useState(0);
  const [postMerge, setPostMerge] = useState<
    Array<{ prNumber: number; title: string; correlationNote: string; status: string }>
  >([]);
  const [postMergeTotal, setPostMergeTotal] = useState(0);
  const [feedback, setFeedback] = useState<{
    totalSignals: number;
    bySignalKind: Record<string, number>;
    policyMutationMode: string;
  } | null>(null);
  const [intelJobs, setIntelJobs] = useState<
    Array<{
      id: number;
      status: string;
      eventName: string;
      attempts: number;
      maxAttempts: number;
      lastError: string | null;
      updatedAt: string;
    }>
  >([]);
  const [latestScan, setLatestScan] = useState<{
    sha?: string;
    trigger?: string;
    fileCount?: number;
    nodeCount?: number;
    cycleCount?: number;
    status?: string;
    reason?: string;
    complete?: boolean;
    partial?: boolean;
    treeTruncated?: boolean;
    maxFilesReached?: boolean;
    maxBytesReached?: boolean;
    eligibleFiles?: number;
    fetchedFiles?: number;
    skippedFiles?: number;
    updated_at?: string;
  } | null>(null);

  const pollTicksRef = useRef(0);
  // L-1: Monotonic request generation prevents stale responses from overwriting newer repo state.
  const requestGenRef = useRef(0);

  // Reset pagination when repository changes.
  useEffect(() => {
    setSandboxOffset(0);
    setGenTestsOffset(0);
    setPostMergeOffset(0);
    setActionMessage(null);
  }, [selectedRepo.repoId]);

  const loadData = useCallback(async () => {
    if (mockMode || !selectedRepo.repoId) {
      setLoading(false);
      return;
    }
    const gen = ++requestGenRef.current;
    const repoId = selectedRepo.repoId;
    setError(null);
    const [a, d, h, c, l, s, g, p, f, j] = await Promise.all([
      repoPilotApi.getArchitecture(repoId),
      repoPilotApi.getDocsIntelligence(repoId),
      repoPilotApi.getRepoHealth(repoId),
      repoPilotApi.getContributors(repoId),
      repoPilotApi.getLanguages(repoId),
      repoPilotApi.listSandboxRuns(repoId, PAGE_SIZE, sandboxOffset),
      repoPilotApi.listGeneratedTests(repoId, PAGE_SIZE, genTestsOffset),
      repoPilotApi.listPostMerge(repoId, PAGE_SIZE, postMergeOffset),
      repoPilotApi.listFeedback(repoId),
      repoPilotApi.listIntelligenceJobs(repoId, 10, 0),
    ]);
    if (gen !== requestGenRef.current) return;
    setArch(a.architecture);
    setDocs(d.docs);
    setHealth(h.latest);
    setContributors(c);
    setLangs(l);
    setSandboxRuns(s.runs);
    setSandboxTotal(s.total ?? s.runs.length);
    setGenTests(g.tests);
    setGenTestsTotal(g.total ?? g.tests.length);
    setPostMerge(p.events);
    setPostMergeTotal(p.total ?? p.events.length);
    setFeedback(f);
    setIntelJobs(j.jobs);
    setLatestScan(j.latestScan);
  }, [mockMode, selectedRepo.repoId, sandboxOffset, genTestsOffset, postMergeOffset]);

  useEffect(() => {
    if (mockMode || !selectedRepo.repoId) {
      setLoading(false);
      return;
    }
    const genAtStart = requestGenRef.current + 1;
    setLoading(true);
    loadData()
      .catch((err: unknown) => {
        if (genAtStart === requestGenRef.current) {
          setError(err instanceof Error ? err.message : "Failed to load intelligence");
        }
      })
      .finally(() => {
        if (genAtStart === requestGenRef.current) setLoading(false);
      });
  }, [mockMode, selectedRepo.repoId, loadData]);

  const hasActiveJob = intelJobs.some((j) => j.status === "pending" || j.status === "running");

  useEffect(() => {
    if (mockMode || !selectedRepo.repoId || !hasActiveJob) {
      pollTicksRef.current = 0;
      return;
    }
    const timer = window.setInterval(() => {
      pollTicksRef.current += 1;
      if (pollTicksRef.current > MAX_POLL_TICKS) {
        window.clearInterval(timer);
        return;
      }
      loadData().catch(() => {
        /* keep previous state visible on transient poll error */
      });
    }, 3000);
    return () => {
      window.clearInterval(timer);
    };
  }, [mockMode, selectedRepo.repoId, hasActiveJob, loadData]);

  const handleTriggerScan = async () => {
    if (!selectedRepo.repoId || submittingScan || hasActiveJob) return;
    setSubmittingScan(true);
    setError(null);
    setActionMessage(null);
    try {
      // H-1: Never send client-supplied empty `files: {}`; worker fetches bounded repo source.
      const res = await repoPilotApi.enqueueIntelligenceJob(
        selectedRepo.repoId,
        "repository_scan",
        { changed_files: [] }
      );
      setActionMessage(
        res.accepted
          ? `Scan job queued (#${res.jobId}). Status updates automatically.`
          : `Duplicate scan request skipped (${res.jobId}).`
      );
      pollTicksRef.current = 0;
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to enqueue repository scan");
    } finally {
      setSubmittingScan(false);
    }
  };

  if (mockMode) {
    return (
      <EmptyState
        title="Intelligence requires live backend mode"
        description="Set NEXT_PUBLIC_DATA_MODE=live and sign in to inspect architecture, health, sandbox runs, and post-merge proposals."
      />
    );
  }

  if (!authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view repository intelligence"
        description="Authenticate with GitHub to inspect repository graphs, docs coverage, sandbox history, and recovery proposals."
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

  const scanBadgeTone =
    latestScan?.status === "completed"
      ? "open"
      : latestScan?.status === "failed"
        ? "danger"
        : "attention";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-fg">Intelligence</h1>
          <p className="text-xs text-fg-muted">
            Evidence-backed architecture, knowledge graph, documentation drift, explainable health, sandbox verification, and recovery proposals for {selectedRepo.fullName}.
          </p>
        </div>
        <button
          type="button"
          onClick={handleTriggerScan}
          disabled={submittingScan || hasActiveJob || !selectedRepo.repoId}
          className="rounded-md border border-border bg-fg px-3 py-1.5 text-xs font-medium text-canvas disabled:cursor-not-allowed disabled:opacity-50"
        >
          {submittingScan ? "Queueing…" : hasActiveJob ? "Scan running…" : "Run scan"}
        </button>
      </div>

      {actionMessage && (
        <div className="rounded-md border border-border bg-canvas-subtle p-3 text-xs text-fg">
          {actionMessage}
        </div>
      )}

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      <Card>
        <CardHeader>
          Intelligence jobs & latest scan{" "}
          {latestScan?.status ? `· ${latestScan.status}` : ""}
        </CardHeader>
        <div className="space-y-2 p-4 text-xs">
          {latestScan && (
            <div className="flex flex-wrap items-center gap-2 text-fg-muted">
              <Badge tone={scanBadgeTone}>{latestScan.status ?? "unknown"}</Badge>
              <span>
                <span className="font-mono text-fg">{latestScan.fileCount ?? 0}</span> files
                {latestScan.eligibleFiles !== undefined
                  ? ` / ${latestScan.eligibleFiles} eligible`
                  : ""}
                , <span className="font-mono text-fg">{latestScan.cycleCount ?? 0}</span> cycles (
                {latestScan.trigger ?? "manual"})
              </span>
              {latestScan.partial && (
                <Badge tone="attention">Partial snapshot</Badge>
              )}
              {latestScan.skippedFiles ? (
                <span className="text-fg-muted">
                  ({latestScan.skippedFiles} skipped
                  {latestScan.treeTruncated ? ", tree truncated" : ""}
                  {latestScan.maxFilesReached ? ", max files hit" : ""}
                  {latestScan.maxBytesReached ? ", max bytes hit" : ""})
                </span>
              ) : null}
              {latestScan.reason && (
                <span className="text-attention">Reason: {latestScan.reason}</span>
              )}
            </div>
          )}
          {intelJobs.length === 0 ? (
            <p className="text-fg-muted">
              No queued intelligence jobs yet. Pushes to the default branch, merged PR failures, or
              the Run scan button enqueue jobs on the durable worker queue.
            </p>
          ) : (
            <ul className="divide-y divide-border-muted">
              {intelJobs.slice(0, 6).map((j) => (
                <li key={j.id} className="flex items-center justify-between py-1.5">
                  <span className="font-mono text-fg">
                    #{j.id} · {j.eventName || "intelligence"}
                  </span>
                  <div className="flex items-center gap-2">
                    {j.lastError && <span className="text-danger">{j.lastError}</span>}
                    <Badge
                      tone={
                        j.status === "done"
                          ? "open"
                          : j.status === "dead"
                            ? "danger"
                            : "attention"
                      }
                    >
                      {j.status}
                    </Badge>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Card>

      <div className="flex flex-wrap gap-2 border-b border-border pb-2 text-xs">
        {(
          [
            ["architecture", "Architecture & Graph"],
            ["health", "Docs, Health & Contributors"],
            ["sandbox", "Sandbox, Tests & Languages"],
            ["postmerge", "Post-Merge & Feedback"],
            ["mergeexec", "MergeExecutor"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={
              tab === key
                ? "rounded-md bg-fg px-3 py-1.5 font-medium text-canvas"
                : "rounded-md border border-border bg-canvas px-3 py-1.5 text-fg-muted hover:text-fg"
            }
          >
            {label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="space-y-3">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : tab === "architecture" ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>Knowledge graph summary</CardHeader>
            <dl className="divide-y divide-border-muted text-xs">
              <div className="flex justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Files indexed</dt>
                <dd className="font-mono text-fg">{arch?.fileCount ?? 0}</dd>
              </div>
              <div className="flex justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Total nodes / edges</dt>
                <dd className="font-mono text-fg">
                  {arch?.nodeCount ?? 0} / {arch?.edgeCount ?? 0}
                </dd>
              </div>
              <div className="flex justify-between px-4 py-2.5">
                <dt className="text-fg-muted">Circular dependencies</dt>
                <dd>
                  <Badge tone={(arch?.cycles.length ?? 0) > 0 ? "danger" : "open"}>
                    {arch?.cycles.length ?? 0}
                  </Badge>
                </dd>
              </div>
            </dl>
          </Card>
          <Card>
            <CardHeader>Coupling hotspots</CardHeader>
            {(arch?.hotspots.length ?? 0) === 0 ? (
              <p className="p-4 text-xs text-fg-muted">
                No architecture scan recorded yet. Click Run scan or push to the default branch.
              </p>
            ) : (
              <ul className="divide-y divide-border-muted text-xs">
                {arch?.hotspots.slice(0, 6).map((h) => (
                  <li key={h.path} className="flex justify-between px-4 py-2">
                    <span className="truncate font-mono text-fg">{h.path}</span>
                    <span className="text-fg-muted">
                      in:{h.inDegree} out:{h.outDegree}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      ) : tab === "health" ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>Repository health & docs coverage</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              <p className="text-fg">{health?.summary ?? "No health snapshot recorded yet."}</p>
              <p className="text-fg-muted">
                Docs coverage: {docs?.documentedSymbols ?? 0}/{docs?.totalPublicSymbols ?? 0}{" "}
                public symbols
                {docs?.documentationCoverageRatio !== null &&
                docs?.documentationCoverageRatio !== undefined
                  ? ` (${Math.round(docs.documentationCoverageRatio * 100)}%)`
                  : ""}
              </p>
              {(health?.warnings ?? []).map((w) => (
                <p key={w} className="text-attention">
                  • {w}
                </p>
              ))}
            </div>
          </Card>
          <Card>
            <CardHeader>Collaboration context (non-ranking)</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              <p className="text-fg-muted">{contributors?.note}</p>
              {(contributors?.collaborators.length ?? 0) === 0 ? (
                <p className="text-fg-muted">No recorded repository collaborators yet.</p>
              ) : (
                <ul className="divide-y divide-border-muted">
                  {contributors?.collaborators.map((c) => (
                    <li key={c.login} className="flex justify-between py-1.5">
                      <span className="font-medium text-fg">{c.login}</span>
                      <span className="text-fg-muted">
                        PRs:{c.prsAuthored} · Approvals:{c.approvalsRecorded} · Issues:
                        {c.issuesAuthored}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </Card>
        </div>
      ) : tab === "sandbox" ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>
              Sandbox runs ({sandboxTotal}) & generated tests ({genTestsTotal})
            </CardHeader>
            <div className="space-y-2 p-4 text-xs">
              {sandboxRuns.length === 0 ? (
                <p className="text-fg-muted">No sandbox runs recorded yet.</p>
              ) : (
                <ul className="space-y-1">
                  {sandboxRuns.map((r) => (
                    <li key={r.id} className="flex justify-between font-mono text-fg-muted">
                      <span>
                        {r.language} · {r.command}
                      </span>
                      <span>
                        {r.status} ({r.durationMs}ms)
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {sandboxTotal > PAGE_SIZE && (
                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    disabled={sandboxOffset === 0}
                    onClick={() => setSandboxOffset((o) => Math.max(0, o - PAGE_SIZE))}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Prev runs
                  </button>
                  <button
                    type="button"
                    disabled={sandboxOffset + PAGE_SIZE >= sandboxTotal}
                    onClick={() => setSandboxOffset((o) => o + PAGE_SIZE)}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Next runs
                  </button>
                </div>
              )}
              {genTests.length > 0 && (
                <ul className="space-y-1 border-t border-border-muted pt-2">
                  {genTests.map((t) => (
                    <li key={t.id} className="flex flex-wrap items-center gap-2 text-fg-muted">
                      <code className="font-mono">{t.filePath}</code>
                      <Badge tone="neutral">
                        {t.syntaxValidatedOnly !== false
                          ? "Syntax valid only (not executed)"
                          : t.status}
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
              {genTestsTotal > PAGE_SIZE && (
                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    disabled={genTestsOffset === 0}
                    onClick={() => setGenTestsOffset((o) => Math.max(0, o - PAGE_SIZE))}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Prev tests
                  </button>
                  <button
                    type="button"
                    disabled={genTestsOffset + PAGE_SIZE >= genTestsTotal}
                    onClick={() => setGenTestsOffset((o) => o + PAGE_SIZE)}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Next tests
                  </button>
                </div>
              )}
            </div>
          </Card>
          <Card>
            <CardHeader>Language adapters & Git forges</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              <p className="text-fg-muted">
                Detected: {(langs?.detected ?? []).join(", ") || "none scanned yet"}
              </p>
              <ul className="space-y-1">
                {(langs?.adapters ?? []).map((a) => (
                  <li key={a.language} className="flex justify-between">
                    <span className="font-medium text-fg">{a.language}</span>
                    <span className="font-mono text-fg-muted">{a.checks.join(", ")}</span>
                  </li>
                ))}
              </ul>
              <ul className="space-y-1 border-t border-border-muted pt-2">
                {Object.entries(langs?.forges ?? {}).map(([name, info]) => (
                  <li key={name} className="flex justify-between">
                    <span className="text-fg">{name}</span>
                    <Badge tone={info.liveVerified ? "open" : "neutral"}>{info.status}</Badge>
                  </li>
                ))}
              </ul>
            </div>
          </Card>
        </div>
      ) : tab === "mergeexec" ? (
        <MergeExecutorPanel repoId={selectedRepo.repoId} />
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>Post-merge recovery proposals ({postMergeTotal})</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              {postMerge.length === 0 ? (
                <p className="text-fg-muted">No post-merge failure correlations recorded.</p>
              ) : (
                <ul className="space-y-2">
                  {postMerge.map((ev, idx) => (
                    <li key={`${ev.prNumber}-${idx}`} className="border-b border-border-muted pb-2">
                      <p className="font-semibold text-fg">{ev.title}</p>
                      <p className="text-fg-muted">{ev.correlationNote}</p>
                      <Badge tone="attention">
                        Advisory proposal — human approval required
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
              {postMergeTotal > PAGE_SIZE && (
                <div className="flex items-center justify-end gap-2 pt-2">
                  <button
                    type="button"
                    disabled={postMergeOffset === 0}
                    onClick={() => setPostMergeOffset((o) => Math.max(0, o - PAGE_SIZE))}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={postMergeOffset + PAGE_SIZE >= postMergeTotal}
                    onClick={() => setPostMergeOffset((o) => o + PAGE_SIZE)}
                    className="rounded border border-border px-2 py-1 disabled:opacity-50"
                  >
                    Next
                  </button>
                </div>
              )}
            </div>
          </Card>
          <Card>
            <CardHeader>Maintainer feedback ({feedback?.totalSignals ?? 0})</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              <p className="text-fg-muted">
                Policy mode: <strong>{feedback?.policyMutationMode ?? "advisory_only"}</strong>
              </p>
              {Object.entries(feedback?.bySignalKind ?? {}).map(([kind, count]) => (
                <div key={kind} className="flex justify-between">
                  <span className="text-fg">{kind}</span>
                  <span className="font-mono text-fg-muted">{count}</span>
                </div>
              ))}
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
