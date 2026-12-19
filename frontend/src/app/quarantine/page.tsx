"use client";

import React, { useState } from "react";
import { AlertTriangle, Lock, ShieldAlert, ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { Badge, Button, Card, CardHeader, Dialog, EmptyState } from "@/components/ui/primitives";
import { formatTimestamp } from "@/lib/utils/format";
import type { QuarantineItem } from "@/types/repopilot";

export default function QuarantinePage() {
  const { selectedRepo, quarantineItems, recordQuarantineDecisionLocal } = useRepoPilot();
  const [inspecting, setInspecting] = useState<QuarantineItem | null>(null);
  const [decisionNote, setDecisionNote] = useState("");

  const items = quarantineItems.filter((q) => q.repoId === selectedRepo.repoId);

  function handleDecision(decision: "approved" | "rejected") {
    if (!inspecting || !inspecting.allowsHumanApproval) return;
    recordQuarantineDecisionLocal(inspecting.id, decision, decisionNote.trim());
    setInspecting(null);
    setDecisionNote("");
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
        <Badge tone="attention">Mock mode · no GitHub write executed</Badge>
      </div>

      {items.length === 0 ? (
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
        onClose={() => setInspecting(null)}
      >
        {inspecting && (
          <div className="space-y-3 text-xs">
            <div className="rounded-md border border-border bg-canvas-subtle p-3">
              <p className="font-semibold text-fg">Proposed payload</p>
              <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] text-fg-muted">
                {inspecting.proposedPayload}
              </pre>
            </div>

            <div>
              <p className="font-semibold text-fg">Policy evidence</p>
              <ul className="mt-1 list-disc space-y-1 pl-4 text-fg-muted">
                {inspecting.evidenceSummary.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>

            {inspecting.allowsHumanApproval && inspecting.status === "pending" ? (
              <div className="space-y-2 border-t border-border pt-3">
                <label className="block font-medium text-fg" htmlFor="decision-note">
                  Decision note (recorded in mock audit state)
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
                    <Button size="sm" variant="danger" onClick={() => handleDecision("rejected")}>
                      Reject
                    </Button>
                    <Button size="sm" variant="primary" onClick={() => handleDecision("approved")}>
                      Approve for rescreen (mock)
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
