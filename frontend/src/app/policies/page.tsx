"use client";

import React, { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { AlertTriangle, ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { Badge, Button, Card, CardHeader, Dialog } from "@/components/ui/primitives";
import type { PolicyConfig } from "@/types/repopilot";

const policySchema = z.object({
  enabled: z.boolean(),
  agentMode: z.enum(["comment_only", "comment_and_merge"]),
  replyToIssues: z.boolean(),
  requireExplicitMergeApproval: z.boolean(),
  requireCiPass: z.boolean(),
  maxAutoMergeLines: z.coerce.number().int().min(1).max(500),
  maxCommentsPerHour: z.coerce.number().int().min(1).max(100),
  maxLabelsPerHour: z.coerce.number().int().min(1).max(100),
  vetoWindowHours: z.coerce.number().int().min(0).max(72),
  duplicateThreshold: z.coerce.number().min(0.5).max(1.0),
  protectedPathsText: z.string().min(1, "Keep at least one protected path glob"),
  allowDocsAutoMerge: z.boolean(),
  allowMediumWithAck: z.boolean(),
  blockSecuritySensitive: z.literal(true, {
    errorMap: () => ({ message: "Security-sensitive PRs must remain blocked by hard floor" }),
  }),
});

type PolicyFormValues = z.infer<typeof policySchema>;

function toFormValues(p: PolicyConfig): PolicyFormValues {
  return {
    enabled: p.enabled,
    agentMode: p.agentMode,
    replyToIssues: p.replyToIssues,
    requireExplicitMergeApproval: p.requireExplicitMergeApproval,
    requireCiPass: p.requireCiPass,
    maxAutoMergeLines: p.maxAutoMergeLines,
    maxCommentsPerHour: p.maxCommentsPerHour,
    maxLabelsPerHour: p.maxLabelsPerHour,
    vetoWindowHours: p.vetoWindowHours,
    duplicateThreshold: p.duplicateThreshold,
    protectedPathsText: p.protectedPaths.join("\n"),
    allowDocsAutoMerge: p.allowDocsAutoMerge,
    allowMediumWithAck: p.allowMediumWithAck,
    blockSecuritySensitive: true,
  };
}

export default function PoliciesPage() {
  const { selectedRepo, policies, updatePolicyLocal } = useRepoPilot();
  const current = policies[selectedRepo.repoId]!;
  const [pendingSave, setPendingSave] = useState<PolicyConfig | null>(null);
  const [formErrors, setFormErrors] = useState<string[]>([]);

  const {
    register,
    handleSubmit,
    reset,
    formState: { isDirty },
  } = useForm<PolicyFormValues>({
    defaultValues: toFormValues(current),
  });

  useEffect(() => {
    reset(toFormValues(current));
    setFormErrors([]);
  }, [current, reset]);

  const onSubmit = handleSubmit((raw) => {
    const parsed = policySchema.safeParse(raw);
    if (!parsed.success) {
      setFormErrors(parsed.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`));
      return;
    }
    setFormErrors([]);
    const v = parsed.data;
    const paths = v.protectedPathsText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    setPendingSave({
      repoId: selectedRepo.repoId,
      enabled: v.enabled,
      agentMode: v.agentMode,
      replyToIssues: v.replyToIssues,
      requireExplicitMergeApproval: v.requireExplicitMergeApproval,
      requireCiPass: v.requireCiPass,
      maxAutoMergeLines: v.maxAutoMergeLines,
      maxCommentsPerHour: v.maxCommentsPerHour,
      maxLabelsPerHour: v.maxLabelsPerHour,
      vetoWindowHours: v.vetoWindowHours,
      duplicateThreshold: v.duplicateThreshold,
      protectedPaths: paths,
      allowDocsAutoMerge: v.allowDocsAutoMerge,
      allowMediumWithAck: v.allowMediumWithAck,
      blockSecuritySensitive: true,
    });
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-fg">Policies</h1>
          <p className="text-xs text-fg-muted">
            Local mock editor mirroring <code className="rounded bg-canvas-inset px-1 font-mono">holiday-mode.yml</code> rules. No backend policy update endpoint exists yet.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {isDirty && <Badge tone="attention">Unsaved changes</Badge>}
          <Badge>Mock state only</Badge>
        </div>
      </div>

      {formErrors.length > 0 && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          <p className="font-semibold">Validation errors</p>
          <ul className="mt-1 list-disc pl-4">
            {formErrors.map((err) => (
              <li key={err}>{err}</li>
            ))}
          </ul>
        </div>
      )}

      <form onSubmit={onSubmit} className="space-y-4">
        <Card>
          <CardHeader>
            <span className="flex items-center gap-1.5">
              <ShieldCheck className="h-4 w-4 text-open" /> Automation & merge controls
            </span>
          </CardHeader>
          <div className="grid grid-cols-1 gap-4 p-4 text-xs sm:grid-cols-2">
            <label className="flex items-center gap-2">
              <input type="checkbox" {...register("enabled")} className="rounded border-border" />
              <span className="font-medium text-fg">Master switch enabled</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" {...register("replyToIssues")} className="rounded border-border" />
              <span className="font-medium text-fg">Draft grounded replies to issues</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                {...register("requireExplicitMergeApproval")}
                className="rounded border-border"
              />
              <span className="font-medium text-fg">Require explicit maintainer approval</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" {...register("requireCiPass")} className="rounded border-border" />
              <span className="font-medium text-fg">Require passing CI on HEAD SHA</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" {...register("allowDocsAutoMerge")} className="rounded border-border" />
              <span className="font-medium text-fg">Allow docs-only auto-merge rule</span>
            </label>
            <label className="flex items-center gap-2 text-fg-muted">
              <input
                type="checkbox"
                checked
                disabled
                className="rounded border-border"
              />
              <span>Block security-sensitive PRs (hard floor)</span>
            </label>

            <div>
              <label className="block font-medium text-fg" htmlFor="agentMode">
                Agent mode
              </label>
              <select
                id="agentMode"
                {...register("agentMode")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              >
                <option value="comment_only">comment_only</option>
                <option value="comment_and_merge">comment_and_merge</option>
              </select>
            </div>

            <div>
              <label className="block font-medium text-fg" htmlFor="vetoWindowHours">
                Veto window (hours)
              </label>
              <input
                id="vetoWindowHours"
                type="number"
                {...register("vetoWindowHours")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              />
            </div>
          </div>
        </Card>

        <Card>
          <CardHeader>Thresholds & rate limits</CardHeader>
          <div className="grid grid-cols-1 gap-4 p-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <label className="block font-medium text-fg" htmlFor="maxAutoMergeLines">
                Max auto-merge lines
              </label>
              <input
                id="maxAutoMergeLines"
                type="number"
                {...register("maxAutoMergeLines")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              />
            </div>
            <div>
              <label className="block font-medium text-fg" htmlFor="maxCommentsPerHour">
                Max comments / hour
              </label>
              <input
                id="maxCommentsPerHour"
                type="number"
                {...register("maxCommentsPerHour")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              />
            </div>
            <div>
              <label className="block font-medium text-fg" htmlFor="maxLabelsPerHour">
                Max labels / hour
              </label>
              <input
                id="maxLabelsPerHour"
                type="number"
                {...register("maxLabelsPerHour")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              />
            </div>
            <div>
              <label className="block font-medium text-fg" htmlFor="duplicateThreshold">
                Duplicate threshold
              </label>
              <input
                id="duplicateThreshold"
                type="number"
                step="0.01"
                {...register("duplicateThreshold")}
                className="mt-1 w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-fg"
              />
            </div>
          </div>
        </Card>

        <Card>
          <CardHeader>Protected path globs (one per line)</CardHeader>
          <div className="space-y-2 p-4 text-xs">
            <textarea
              rows={4}
              aria-label="Protected path globs"
              {...register("protectedPathsText")}
              className="w-full rounded-md border border-border bg-canvas px-2.5 py-1.5 font-mono text-[11px] text-fg"
            />
            <p className="text-fg-muted">
              Any PR touching these paths is denied by deterministic policy (`hard_floor.paths`).
            </p>
          </div>
        </Card>

        <div className="flex items-center justify-end gap-2">
          <Button
            type="button"
            disabled={!isDirty}
            onClick={() => reset(toFormValues(current))}
          >
            Discard changes
          </Button>
          <Button type="submit" variant="primary" disabled={!isDirty}>
            Review & save policy
          </Button>
        </div>
      </form>

      <Dialog
        open={pendingSave !== null}
        title="Confirm policy update (mock mode)"
        description="This updates local frontend preview state only; no backend policy endpoint is connected."
        onClose={() => setPendingSave(null)}
      >
        <div className="space-y-3 text-xs">
          <p className="flex items-start gap-2 text-fg-muted">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-attention" />
            Changes for <strong>{selectedRepo.fullName}</strong> will be stored in memory until page refresh.
          </p>
          <div className="flex justify-end gap-2">
            <Button size="sm" onClick={() => setPendingSave(null)}>
              Cancel
            </Button>
            <Button
              size="sm"
              variant="primary"
              onClick={() => {
                if (pendingSave) updatePolicyLocal(selectedRepo.repoId, pendingSave);
                setPendingSave(null);
              }}
            >
              Confirm save (mock)
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
