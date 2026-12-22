"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { repoPilotApi } from "@/lib/api/client";
import { Badge, Card, CardHeader, Skeleton } from "@/components/ui/primitives";

type ExecutionRow = Awaited<
  ReturnType<typeof repoPilotApi.listMergeExecutions>
>["executions"][number];

const ACTIVE_STATES = new Set([
  "queued",
  "validating",
  "executing",
  "branch_created",
  "pull_request_created",
]);
const MAX_POLL_TICKS = 12;

export function MergeExecutorPanel({ repoId }: { repoId: string }) {
  const [rows, setRows] = useState<ExecutionRow[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const reqGenRef = useRef(0);
  const pollTicksRef = useRef(0);

  const load = useCallback(async () => {
    if (!repoId) return;
    const gen = ++reqGenRef.current;
    setError(null);
    const res = await repoPilotApi.listMergeExecutions(repoId, 20, 0);
    if (gen !== reqGenRef.current) return;
    setRows(res.executions);
    setEnabled(res.enabled);
  }, [repoId]);

  useEffect(() => {
    setLoading(true);
    const genAtStart = reqGenRef.current + 1;
    load()
      .catch((err: unknown) => {
        if (genAtStart === reqGenRef.current) {
          setError(err instanceof Error ? err.message : "Failed to load merge executions");
        }
      })
      .finally(() => {
        if (genAtStart === reqGenRef.current) setLoading(false);
      });
  }, [repoId, load]);

  const hasActive = rows.some((r) => ACTIVE_STATES.has(r.status));
  useEffect(() => {
    if (!hasActive || !repoId) {
      pollTicksRef.current = 0;
      return;
    }
    const timer = window.setInterval(() => {
      pollTicksRef.current += 1;
      if (pollTicksRef.current > MAX_POLL_TICKS) {
        window.clearInterval(timer);
        return;
      }
      load().catch(() => {
        /* keep previous UI state on transient poll error */
      });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActive, repoId, load]);

  const runAction = async (execId: string, fn: () => Promise<unknown>) => {
    setBusyId(execId);
    setError(null);
    try {
      await fn();
      pollTicksRef.current = 0;
      await load();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusyId(null);
    }
  };

  if (loading) {
    return <Skeleton className="h-32 w-full" />;
  }

  return (
    <Card>
      <CardHeader>
        MergeExecutor (PR creation only · {enabled ? "Enabled" : "Disabled"})
      </CardHeader>
      <div className="space-y-3 p-4 text-xs">
        <div className="rounded-md border border-border bg-canvas-subtle p-2.5 text-fg-muted">
          <strong>Safety notice:</strong> RepoPilot creates a dedicated branch and pull request and{" "}
          <strong>never automatically merges it</strong>. Feature flag{" "}
          <code>MERGE_EXECUTOR_ENABLED</code> is currently{" "}
          <strong>{enabled ? "true" : "false"}</strong>.
        </div>

        {error && (
          <div className="rounded-md border border-danger/40 bg-danger-subtle p-2 text-danger">
            {error}
          </div>
        )}

        {rows.length === 0 ? (
          <p className="text-fg-muted">No MergeExecutor proposals recorded for this repository.</p>
        ) : (
          <ul className="divide-y divide-border-muted">
            {rows.map((ex) => {
              const tone =
                ex.status === "completed"
                  ? "open"
                  : ex.status === "failed" || ex.status === "rejected" || ex.status === "stale"
                    ? "danger"
                    : "attention";
              const isBusy = busyId === ex.execId;
              return (
                <li key={ex.execId} className="space-y-2 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <p className="font-semibold text-fg">{ex.title}</p>
                      <p className="font-mono text-fg-muted">
                        base: {ex.baseBranch}@{ex.expectedBaseSha.slice(0, 7)} →{" "}
                        {ex.executionBranch} · {ex.changedFiles.length} file(s)
                      </p>
                    </div>
                    <Badge tone={tone}>{ex.status}</Badge>
                  </div>
                  {ex.approval && (
                    <p className="text-fg-muted">
                      Approved by <strong>{ex.approval.approvedBy}</strong> at{" "}
                      {ex.approval.approvedAt}
                    </p>
                  )}
                  {ex.validation && (
                    <p className="text-fg-muted">
                      Validation: <code>{ex.validation.mode}</code> (code executed:{" "}
                      {String(ex.validation.codeExecuted)})
                    </p>
                  )}
                  {ex.pullRequestNumber && (
                    <p className="text-fg">
                      PR #{ex.pullRequestNumber}{" "}
                      {ex.pullRequestUrl ? (
                        <a
                          href={ex.pullRequestUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="underline"
                        >
                          View on GitHub
                        </a>
                      ) : null}
                    </p>
                  )}
                  {ex.failureReason && (
                    <p className="text-danger">Reason: {ex.failureReason}</p>
                  )}
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-fg-muted">
                      Audit entries: {ex.auditLog?.length ?? 0}
                    </span>
                    {ex.status === "pending_approval" && (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            runAction(ex.execId, () =>
                              repoPilotApi.approveMergeExecution(
                                repoId,
                                ex.execId,
                                ex.proposalDigest
                              )
                            )
                          }
                          className="rounded border border-border bg-fg px-2.5 py-1 text-canvas disabled:opacity-50"
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            runAction(ex.execId, () =>
                              repoPilotApi.rejectMergeExecution(repoId, ex.execId)
                            )
                          }
                          className="rounded border border-border px-2.5 py-1 text-fg disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </>
                    )}
                    {ex.status === "approved" && (
                      <button
                        type="button"
                        disabled={isBusy || !enabled}
                        title={!enabled ? "MERGE_EXECUTOR_ENABLED is false" : undefined}
                        onClick={() =>
                          runAction(ex.execId, () =>
                            repoPilotApi.executeMergeExecution(repoId, ex.execId)
                          )
                        }
                        className="rounded border border-border bg-fg px-2.5 py-1 text-canvas disabled:opacity-50"
                      >
                        {enabled ? "Execute (create PR)" : "Execution disabled"}
                      </button>
                    )}
                    {!["completed", "rejected", "failed", "cancelled", "stale"].includes(
                      ex.status
                    ) && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() =>
                          runAction(ex.execId, () =>
                            repoPilotApi.cancelMergeExecution(repoId, ex.execId)
                          )
                        }
                        className="rounded border border-border px-2.5 py-1 text-fg-muted disabled:opacity-50"
                      >
                        Cancel
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Card>
  );
}
