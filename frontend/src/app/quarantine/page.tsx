"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Lock, ShieldAlert, ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { repoPilotApi } from "@/lib/api/client";
import {
  Badge,
  Button,
  Card,
  CardHeader,
  Dialog,
  EmptyState,
  Skeleton,
} from "@/components/ui/primitives";
import { formatTimestamp } from "@/lib/utils/format";
import type { QuarantineItem } from "@/types/repopilot";

export default function QuarantinePage() {
  const {
    selectedRepo,
    quarantineItems,
    recordQuarantineDecisionLocal,
    mockMode,
    authLoading,
    authUser,
    loginUrl,
    pushToast,
  } = useRepoPilot();
  const [liveItems, setLiveItems] = useState<QuarantineItem[]>([]);
  const [loading, setLoading] = useState(!mockMode);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [inspecting, setInspecting] = useState<QuarantineItem | null>(null);
  const [decisionNote, setDecisionNote] = useState("");

  const loadLiveQuarantine = useCallback(async () => {
    if (mockMode) return;
    if (!selectedRepo.repoId) {
      setLiveItems([]);
      setLoading(false);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const rows = await repoPilotApi.listQuarantine(selectedRepo.repoId);
      setLiveItems(rows);
    } catch (err) {
      setLiveItems([]);
      setError(err instanceof Error ? err.message : "Failed to load quarantine queue");
    } finally {
      setLoading(false);
    }
  }, [mockMode, selectedRepo.repoId]);

  useEffect(() => {
    if (!mockMode) {
      void loadLiveQuarantine();
    }
  }, [mockMode, loadLiveQuarantine]);

  const items = mockMode
    ? quarantineItems.filter((q) => q.repoId === selectedRepo.repoId)
    : liveItems;

  async function handleDecision(decision: "approved" | "rejected") {
    if (!inspecting || !inspecting.allowsHumanApproval) return;
    const note = decisionNote.trim();
    if (mockMode) {
      recordQuarantineDecisionLocal(inspecting.id, decision, note);
      setInspecting(null);
      setDecisionNote("");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const apiDecision = decision === "approved" ? "release" : "reject";
      const res = await repoPilotApi.decideQuarantine(
        selectedRepo.repoId,
        inspecting.id,
        apiDecision,
        note
      );
      pushToast({
        tone: apiDecision === "release" ? "warning" : "info",
        title: `Item ${res.state.toLowerCase()}`,
        description: res.requiresRescreen
          ? "Item released for mandatory rescreening before any privileged action."
          : "Decision recorded on the backend.",
      });
      setInspecting(null);
      setDecisionNote("");
      await loadLiveQuarantine();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to record quarantine decision";
      setError(msg);
      pushToast({ tone: "danger", title: "Decision failed", description: msg });
    } finally {
      setSubmitting(false);
    }
  }

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to view quarantine queue"
        description="Authenticate with GitHub to review held items."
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
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-fg">Quarantine</h1>
          <p className="text-xs text-fg-muted">
            Actions held by deterministic policy. Hard security floors cannot be overridden in RepoPilot.
          </p>
        </div>
        {mockMode && <Badge tone="attention">Mock mode · no GitHub write executed</Badge>}
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

      {loading ? (
        <div className="space-y-3">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<ShieldCheck className="h-6 w-6" />}
          title="Quarantine queue is empty"
          description="No actions are currently held by policy for this repository."
        />
      ) : (
        <div className="space-y-3">
          {items.map((item) => (
            <Card key={item.id}>
              <CardHeader>
                <div className="flex flex-wrap items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-danger" />
                  <span className="font-mono text-xs">{item.id}</span>
                  <code className="rounded bg-canvas-inset px-1.5 py-0.5 font-mono text-[11px] font-normal text-fg-muted">
                    {item.target}
                  </code>
                  <Badge>{item.proposedAction}</Badge>
                </div>
                <Badge
                  tone={
                    item.status === "hard_blocked"
                      ? "danger"
                      : item.status === "pending"
                        ? "attention"
                        : item.status === "approved"
                          ? "open"
                          : "neutral"
                  }
                >
                  {item.status === "hard_blocked" ? "Hard blocked" : item.status}
                </Badge>
              </CardHeader>
              <div className="flex flex-col justify-between gap-3 p-4 text-xs sm:flex-row sm:items-center">
                <div className="space-y-1.5">
                  <p className="font-semibold text-fg">{item.actionSummary}</p>
                  <p className="text-fg-muted">{item.reason}</p>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-fg-subtle">
                      Rule: <code className="rounded bg-canvas-inset px-1 font-mono text-[11px]">{item.policyRule}</code>
                    </span>
                    <span className="text-fg-subtle">· {formatTimestamp(item.createdAt)}</span>
                  </div>
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {item.riskFlags.map((flag) => (
                      <Badge key={flag} tone="danger">
                        {flag}
                      </Badge>
                    ))}
                  </div>
                  {item.decidedBy && (
                    <p className="pt-1 text-[11px] text-fg-subtle">
                      Decision recorded by <strong>{item.decidedBy}</strong>
                      {item.decisionNote ? ` — "${item.decisionNote}"` : ""}
                    </p>
                  )}
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  {!item.allowsHumanApproval && (
                    <span className="flex items-center gap-1 text-[11px] text-danger">
                      <Lock className="h-3.5 w-3.5" /> No override
                    </span>
                  )}
                  <Button
                    size="sm"
                    onClick={() => {
                      setInspecting(item);
                      setDecisionNote("");
                    }}
                  >
                    Inspect
                  </Button>
                </div>
              </div>
            </Card>
          ))}
        </div>
      )}

      <Dialog
        open={inspecting !== null}
        title={inspecting ? `Inspect ${inspecting.target} (${inspecting.policyRule})` : ""}
        description="Human review never bypasses hard security restrictions or backend authorization."
        onClose={() => !submitting && setInspecting(null)}
      >
        {inspecting && (
          <div className="space-y-3 text-xs">
            <div className="rounded-md border border-border bg-canvas-subtle p-3">
              <p className="font-semibold text-fg">Proposed payload</p>
              <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] text-fg-muted">
                {inspecting.proposedPayload || "(empty)"}
              </pre>
            </div>

            {inspecting.evidenceSummary.length > 0 && (
              <div>
                <p className="font-semibold text-fg">Policy evidence</p>
                <ul className="mt-1 list-disc space-y-1 pl-4 text-fg-muted">
                  {inspecting.evidenceSummary.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              </div>
            )}

            {inspecting.allowsHumanApproval && inspecting.status === "pending" ? (
              <div className="space-y-2 border-t border-border pt-3">
                <label className="block font-medium text-fg" htmlFor="decision-note">
                  Decision note
                </label>
                <textarea
                  id="decision-note"
                  rows={2}
                  value={decisionNote}
                  onChange={(e) => setDecisionNote(e.target.value)}
                  placeholder="Optional reason for release or rejection…"
                  className="w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
                />
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <span className="flex items-center gap-1 text-[11px] text-attention">
                    <AlertTriangle className="h-3.5 w-3.5" /> Releasing triggers mandatory rescreening
                  </span>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="danger"
                      disabled={submitting}
                      onClick={() => void handleDecision("rejected")}
                    >
                      {submitting ? "Saving…" : "Reject"}
                    </Button>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={submitting}
                      onClick={() => void handleDecision("approved")}
                    >
                      {submitting ? "Saving…" : "Release for rescreen"}
                    </Button>
                  </div>
                </div>
              </div>
            ) : (
              <div className="flex items-center justify-between border-t border-border pt-3">
                <span className="flex items-center gap-1.5 text-fg-muted">
                  <Lock className="h-3.5 w-3.5 text-danger" />
                  {inspecting.allowsHumanApproval
                    ? `Decision already recorded: ${inspecting.status}.`
                    : "Hard security floor — approve/reject must be performed directly on GitHub."}
                </span>
                <Button size="sm" onClick={() => setInspecting(null)}>
                  Close
                </Button>
              </div>
            )}
          </div>
        )}
      </Dialog>
    </div>
  );
}
