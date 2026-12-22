"use client";

import React, { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { AlertTriangle, ShieldCheck } from "lucide-react";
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

type BackendConfig = Record<string, unknown>;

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

function fromBackendConfig(repoId: string, raw: BackendConfig): PolicyConfig {
  const agent = (raw.agent ?? {}) as Record<string, unknown>;
  const merge = (raw.merge_policy ?? {}) as Record<string, unknown>;
  const types = (merge.types ?? {}) as Record<string, Record<string, unknown>>;
  const hardFloor = (raw.hard_floor ?? {}) as Record<string, unknown>;
  const limits = (raw.limits ?? {}) as Record<string, unknown>;
  const prClass = (raw.pr_classification ?? {}) as Record<string, unknown>;
  const size = (prClass.size ?? {}) as Record<string, Record<string, unknown>>;
  const docsRule = types.docs ?? {};
  const medRule = types.medium ?? {};
  const medRequires = Array.isArray(medRule.requires) ? medRule.requires.map(String) : [];
  const paths = Array.isArray(hardFloor.never_merge_paths)
    ? hardFloor.never_merge_paths.map(String)
    : [".github/workflows/**", "**/auth/**", "package.json"];
  return {
    repoId,
    enabled: Boolean(merge.enabled ?? false),
    agentMode: agent.mode === "comment_and_merge" ? "comment_and_merge" : "comment_only",
    replyToIssues: Boolean(agent.reply_to_issues ?? true),
    requireExplicitMergeApproval: medRequires.includes("maintainer_ack"),
    requireCiPass: Boolean(hardFloor.require_ci_pass ?? true),
    maxAutoMergeLines: Number(size.small?.max_lines ?? 50),
    maxCommentsPerHour: Number(limits.comments_per_hour ?? 20),
    maxLabelsPerHour: Number(limits.labels_per_hour ?? 60),
    vetoWindowHours: Number(docsRule.veto_window_hours ?? 2),
    duplicateThreshold: Number(agent.duplicate_threshold ?? 0.88),
    protectedPaths: paths.length > 0 ? paths : [".github/workflows/**"],
    allowDocsAutoMerge: Boolean(docsRule.allow ?? false),
    allowMediumWithAck: Boolean(medRule.allow ?? false),
    blockSecuritySensitive: true,
  };
}

function toBackendConfig(base: BackendConfig | null, p: PolicyConfig): BackendConfig {
  const next: BackendConfig = base ? JSON.parse(JSON.stringify(base)) : { version: 1, holiday_mode: { back_on: "TBD" } };
  const agent = ((next.agent ?? {}) as Record<string, unknown>);
  agent.mode = p.agentMode;
  agent.reply_to_issues = p.replyToIssues;
  agent.duplicate_threshold = p.duplicateThreshold;
  next.agent = agent;

  const merge = ((next.merge_policy ?? {}) as Record<string, unknown>);
  merge.enabled = p.enabled;
  const types = ((merge.types ?? {}) as Record<string, Record<string, unknown>>);
  const docs = { ...(types.docs ?? {}) };
  docs.allow = p.allowDocsAutoMerge;
  docs.veto_window_hours = p.vetoWindowHours;
  types.docs = docs;
  const med = { ...(types.medium ?? {}) };
  med.allow = p.allowMediumWithAck;
  const reqs = new Set(Array.isArray(med.requires) ? med.requires.map(String) : ["ci", "generated_tests"]);
  if (p.requireExplicitMergeApproval) reqs.add("maintainer_ack");
  else reqs.delete("maintainer_ack");
  med.requires = Array.from(reqs);
  types.medium = med;
  merge.types = types;
  next.merge_policy = merge;

  const hardFloor = ((next.hard_floor ?? {}) as Record<string, unknown>);
  hardFloor.never_merge_paths = p.protectedPaths;
  hardFloor.require_ci_pass = p.requireCiPass;
  next.hard_floor = hardFloor;

  const limits = ((next.limits ?? {}) as Record<string, unknown>);
  limits.comments_per_hour = p.maxCommentsPerHour;
  limits.labels_per_hour = p.maxLabelsPerHour;
  next.limits = limits;

  const prClass = ((next.pr_classification ?? {}) as Record<string, unknown>);
  const size = ((prClass.size ?? {}) as Record<string, Record<string, unknown>>);
  size.small = { ...(size.small ?? {}), max_lines: p.maxAutoMergeLines, max_files: Number(size.small?.max_files ?? 2) };
  prClass.size = size;
  next.pr_classification = prClass;
  return next;
}

export default function PoliciesPage() {
  const {
    selectedRepo,
    policies,
    updatePolicyLocal,
    mockMode,
    authLoading,
    authUser,
    loginUrl,
    pushToast,
  } = useRepoPilot();
  const [livePolicy, setLivePolicy] = useState<PolicyConfig | null>(null);
  const [rawBackendConfig, setRawBackendConfig] = useState<BackendConfig | null>(null);
  const [policyMeta, setPolicyMeta] = useState<{
    source: string;
    version: number;
    updatedBy: string;
    updatedAt: string;
  } | null>(null);
  const [loading, setLoading] = useState(!mockMode);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingSave, setPendingSave] = useState<PolicyConfig | null>(null);
  const [formErrors, setFormErrors] = useState<string[]>([]);

  const current = mockMode ? (policies[selectedRepo.repoId] ?? null) : livePolicy;

  const {
    register,
    handleSubmit,
    reset,
    formState: { isDirty },
  } = useForm<PolicyFormValues>();

  useEffect(() => {
    if (mockMode) return;
    if (!selectedRepo.repoId) {
      setLivePolicy(null);
      setRawBackendConfig(null);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    repoPilotApi
      .getPolicyWithMeta(selectedRepo.repoId)
      .then((res) => {
        if (!active) return;
        const raw = res.policy;
        setRawBackendConfig(raw);
        setLivePolicy(fromBackendConfig(selectedRepo.repoId, raw));
        setPolicyMeta({
          source: res.source,
          version: res.version,
          updatedBy: res.updatedBy,
          updatedAt: res.updatedAt,
        });
      })
      .catch((err: unknown) => {
        if (!active) return;
        setLivePolicy(null);
        setError(err instanceof Error ? err.message : "Failed to load repository policy");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mockMode, selectedRepo.repoId]);

  useEffect(() => {
    if (current) {
      reset(toFormValues(current));
      setFormErrors([]);
    }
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

  async function confirmSave() {
    if (!pendingSave) return;
    if (mockMode) {
      updatePolicyLocal(selectedRepo.repoId, pendingSave);
      setPendingSave(null);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const payload = toBackendConfig(rawBackendConfig, pendingSave);
      const saved = (await repoPilotApi.updatePolicy(
        selectedRepo.repoId,
        payload
      )) as unknown as BackendConfig;
      setRawBackendConfig(saved);
      setLivePolicy(fromBackendConfig(selectedRepo.repoId, saved));
      setPendingSave(null);
      pushToast({ tone: "success", title: "Policy saved to backend" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to save policy";
      setError(msg);
      pushToast({ tone: "danger", title: "Policy update failed", description: msg });
    } finally {
      setSaving(false);
    }
  }

  if (!mockMode && !authLoading && !authUser) {
    return (
      <EmptyState
        title="Sign in to manage policies"
        description="Authenticate with GitHub to view or edit repository policy rules."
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

  if (loading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-48 w-full" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (!current) {
    return (
      <div className="space-y-3">
        {error && (
          <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
            {error}
          </div>
        )}
        <EmptyState
          title="Policy unavailable"
          description={
            error ?? "Select a connected repository to load its policy configuration."
          }
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-fg">Policies</h1>
          <p className="text-xs text-fg-muted">
            {mockMode ? (
              <>
                Local mock editor mirroring <code className="rounded bg-canvas-inset px-1 font-mono">holiday-mode.yml</code> rules.
              </>
            ) : (
              <>
                Repository policy validated against backend schema and persisted for <code className="rounded bg-canvas-inset px-1 font-mono">{selectedRepo.fullName}</code>.
              </>
            )}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {policyMeta && !mockMode && (
            <Badge>
              v{policyMeta.version} · {policyMeta.source}
              {policyMeta.updatedBy ? ` · by ${policyMeta.updatedBy}` : ""}
            </Badge>
          )}
          {isDirty && <Badge tone="attention">Unsaved changes</Badge>}
          {mockMode && <Badge>Mock state only</Badge>}
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
          {error}
        </div>
      )}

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
              <input type="checkbox" checked disabled className="rounded border-border" />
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
              Any PR touching these paths is denied by deterministic policy (`hard_floor.never_merge_paths`).
            </p>
          </div>
        </Card>

        <div className="flex items-center justify-end gap-2">
          <Button
            type="button"
            disabled={!isDirty || saving}
            onClick={() => reset(toFormValues(current))}
          >
            Discard changes
          </Button>
          <Button type="submit" variant="primary" disabled={!isDirty || saving}>
            Review & save policy
          </Button>
        </div>
      </form>

      <Dialog
        open={pendingSave !== null}
        title={mockMode ? "Confirm policy update (mock mode)" : "Confirm policy update"}
        description={
          mockMode
            ? "This updates local frontend preview state only."
            : "This validates and persists the policy to the backend database and config snapshot."
        }
        onClose={() => !saving && setPendingSave(null)}
      >
        <div className="space-y-3 text-xs">
          <p className="flex items-start gap-2 text-fg-muted">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-attention" />
            Save policy changes for <strong>{selectedRepo.fullName}</strong>?
          </p>
          <div className="flex justify-end gap-2">
            <Button size="sm" disabled={saving} onClick={() => setPendingSave(null)}>
              Cancel
            </Button>
            <Button
              size="sm"
              variant="primary"
              disabled={saving}
              onClick={() => void confirmSave()}
            >
              {saving ? "Saving…" : mockMode ? "Confirm save (mock)" : "Confirm save"}
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
