"use client";

import React, { useEffect, useState } from "react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Card, CardHeader, EmptyState, Skeleton } from "@/components/ui/primitives";

type TabKey = "architecture" | "health" | "sandbox" | "postmerge";

export default function IntelligencePage() {
  const { selectedRepo, mockMode, authLoading, authUser, loginUrl } = useRepoPilot();
  const [tab, setTab] = useState<TabKey>("architecture");
  const [loading, setLoading] = useState(!mockMode);
  const [error, setError] = useState<string | null>(null);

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
  const [genTests, setGenTests] = useState<
    Array<{ id: string; filePath: string; status: string; rationale: string }>
  >([]);
  const [postMerge, setPostMerge] = useState<
    Array<{ prNumber: number; title: string; correlationNote: string; status: string }>
  >([]);
  const [feedback, setFeedback] = useState<{
    totalSignals: number;
    bySignalKind: Record<string, number>;
    policyMutationMode: string;
  } | null>(null);

  useEffect(() => {
    if (mockMode || !selectedRepo.repoId) {
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    Promise.all([
      repoPilotApi.getArchitecture(selectedRepo.repoId),
      repoPilotApi.getDocsIntelligence(selectedRepo.repoId),
      repoPilotApi.getRepoHealth(selectedRepo.repoId),
      repoPilotApi.getContributors(selectedRepo.repoId),
      repoPilotApi.getLanguages(selectedRepo.repoId),
      repoPilotApi.listSandboxRuns(selectedRepo.repoId),
      repoPilotApi.listGeneratedTests(selectedRepo.repoId),
      repoPilotApi.listPostMerge(selectedRepo.repoId),
      repoPilotApi.listFeedback(selectedRepo.repoId),
    ])
      .then(([a, d, h, c, l, s, g, p, f]) => {
        if (!active) return;
        setArch(a.architecture);
        setDocs(d.docs);
        setHealth(h.latest);
        setContributors(c);
        setLangs(l);
        setSandboxRuns(s.runs);
        setGenTests(g.tests);
        setPostMerge(p.events);
        setFeedback(f);
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load intelligence");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mockMode, selectedRepo.repoId]);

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

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-fg">Intelligence</h1>
        <p className="text-xs text-fg-muted">
          Evidence-backed architecture, knowledge graph, documentation drift, explainable health, sandbox verification, and recovery proposals for {selectedRepo.fullName}.
        </p>
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      <div className="flex flex-wrap gap-2 border-b border-border pb-2 text-xs">
        {(
          [
            ["architecture", "Architecture & Graph"],
            ["health", "Docs, Health & Contributors"],
            ["sandbox", "Sandbox, Tests & Languages"],
            ["postmerge", "Post-Merge & Feedback"],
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
                No architecture scan recorded yet. Trigger POST /intelligence/scan to index files.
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
            <CardHeader>Sandbox runs ({sandboxRuns.length}) & generated tests ({genTests.length})</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              {sandboxRuns.length === 0 ? (
                <p className="text-fg-muted">No sandbox runs recorded yet.</p>
              ) : (
                <ul className="space-y-1">
                  {sandboxRuns.slice(0, 6).map((r) => (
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
              {genTests.length > 0 && (
                <ul className="border-t border-border-muted pt-2 space-y-1">
                  {genTests.slice(0, 5).map((t) => (
                    <li key={t.id} className="text-fg-muted">
                      <code className="font-mono">{t.filePath}</code> · {t.status}
                    </li>
                  ))}
                </ul>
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
              <ul className="border-t border-border-muted pt-2 space-y-1">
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
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader>Post-merge recovery proposals ({postMerge.length})</CardHeader>
            <div className="space-y-2 p-4 text-xs">
              {postMerge.length === 0 ? (
                <p className="text-fg-muted">No post-merge failure correlations recorded.</p>
              ) : (
                <ul className="space-y-2">
                  {postMerge.map((ev, idx) => (
                    <li key={`${ev.prNumber}-${idx}`} className="border-b border-border-muted pb-2">
                      <p className="font-semibold text-fg">{ev.title}</p>
                      <p className="text-fg-muted">{ev.correlationNote}</p>
                      <Badge tone="attention">human approval required · no auto-merge</Badge>
                    </li>
                  ))}
                </ul>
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
