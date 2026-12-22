"use client";

import React, { Suspense } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ShieldCheck } from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { getGitHubLoginUrl, sanitizeNextPath } from "@/lib/api/client";

function LoginContent() {
  const params = useSearchParams();
  const { authUser, authLoading, mockMode } = useRepoPilot();
  const nextPath = sanitizeNextPath(params.get("next"));
  const errorCode = params.get("error");
  const expired = params.get("expired") === "1";

  const loginHref = getGitHubLoginUrl(nextPath);

  if (mockMode) {
    return (
      <div className="mx-auto max-w-md rounded-lg border border-border bg-canvas-subtle p-6 text-center text-xs">
        <p className="text-sm font-semibold text-fg">Mock preview mode</p>
        <p className="mt-2 text-fg-muted">
          GitHub authentication is disabled when <code>NEXT_PUBLIC_DATA_MODE</code> is not{" "}
          <code>live</code>.
        </p>
        <Link
          href="/"
          className="mt-4 inline-flex rounded-md border border-border bg-fg px-3 py-1.5 font-medium text-canvas"
        >
          Open dashboard preview
        </Link>
      </div>
    );
  }

  return (
    <div className="mx-auto flex min-h-[75vh] max-w-md flex-col justify-center">
      <div className="rounded-lg border border-border bg-canvas-subtle p-6 shadow-sm">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-md border border-border bg-fg text-canvas">
            <ShieldCheck className="h-4 w-4" />
          </span>
          <div>
            <h1 className="text-base font-semibold text-fg">Sign in to RepoPilot</h1>
            <p className="text-xs text-fg-muted">
              Stand-in AI maintainer for GitHub repositories
            </p>
          </div>
        </div>

        {expired && (
          <div className="mt-4 rounded-md border border-attention/40 bg-attention/10 p-2.5 text-xs text-attention">
            Your session expired. Sign in again to continue.
          </div>
        )}

        {errorCode && (
          <div className="mt-4 rounded-md border border-danger/40 bg-danger-subtle p-2.5 text-xs text-danger">
            Authentication did not complete ({errorCode}). Please try again.
          </div>
        )}

        {authLoading ? (
          <p className="mt-5 text-xs text-fg-muted">Checking existing session…</p>
        ) : authUser ? (
          <div className="mt-5 space-y-3 text-xs">
            <p className="text-fg-muted">
              Signed in as <strong className="text-fg">{authUser.login}</strong>.
            </p>
            <Link
              href={nextPath}
              className="inline-flex w-full justify-center rounded-md border border-border bg-fg px-3 py-2 font-medium text-canvas hover:opacity-90"
            >
              Continue to dashboard
            </Link>
          </div>
        ) : (
          <div className="mt-5 space-y-3">
            <a
              href={loginHref}
              className="inline-flex w-full justify-center rounded-md border border-border bg-fg px-3 py-2 text-xs font-medium text-canvas hover:opacity-90"
            >
              Continue with GitHub
            </a>
            <p className="text-[11px] text-fg-muted">
              Uses your GitHub App authorization. RepoPilot never stores plaintext tokens or
              auto-merges pull requests.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={<div className="p-8 text-xs text-fg-muted">Loading sign-in…</div>}>
      <LoginContent />
    </Suspense>
  );
}
