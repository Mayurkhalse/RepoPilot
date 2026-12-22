"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Bell,
  CircleDot,
  GitPullRequest,
  Home,
  Menu,
  Moon,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Sun,
  User,
  X,
} from "lucide-react";
import { useRepoPilot } from "@/hooks/useRepoPilot";
import { Badge } from "@/components/ui/primitives";
import { cn } from "@/lib/utils/cn";

const NAV_ITEMS = [
  { href: "/", label: "Overview", icon: Home },
  { href: "/issues", label: "Issues", icon: CircleDot },
  { href: "/pull-requests", label: "Pull requests", icon: GitPullRequest },
  { href: "/activity", label: "Activity", icon: Activity },
  { href: "/intelligence", label: "Intelligence", icon: ShieldCheck },
  { href: "/quarantine", label: "Quarantine", icon: ShieldAlert },
  { href: "/policies", label: "Policies", icon: ShieldCheck },
  { href: "/settings", label: "Settings", icon: Settings },
] as const;

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const {
    repos,
    selectedRepo,
    setSelectedRepoId,
    authUser,
    authLoading,
    authError,
    loginUrl,
    logout,
    theme,
    toggleTheme,
    mockMode,
    globalSearch,
    setGlobalSearch,
    toasts,
    dismissToast,
  } = useRepoPilot();
  const [sidebarOpen, setSidebarOpen] = useState(false);

  if (pathname === "/login") {
    return (
      <div className="min-h-screen bg-canvas px-4 py-8 text-fg">
        {children}
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-fg">
      {/* Top Bar */}
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-border bg-canvas-subtle px-3 sm:px-4">
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <button
            type="button"
            className="rounded-md p-1.5 text-fg-muted hover:bg-canvas-inset hover:text-fg lg:hidden"
            onClick={() => setSidebarOpen((v) => !v)}
            aria-label="Toggle navigation"
          >
            {sidebarOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
          </button>

          <Link href="/" className="flex shrink-0 items-center gap-2 font-semibold text-fg">
            <span className="flex h-7 w-7 items-center justify-center rounded-md border border-border bg-fg text-canvas">
              <ShieldCheck className="h-4 w-4" />
            </span>
            <span className="hidden text-sm sm:inline">RepoPilot</span>
          </Link>

          <span className="hidden text-fg-subtle sm:inline">/</span>

          <label className="sr-only" htmlFor="repo-selector">
            Select repository
          </label>
          <select
            id="repo-selector"
            value={selectedRepo.repoId}
            onChange={(e) => setSelectedRepoId(e.target.value)}
            className="max-w-[180px] truncate rounded-md border border-border bg-canvas px-2.5 py-1 text-xs font-medium text-fg hover:border-fg-muted sm:max-w-[240px]"
          >
            {repos.map((r) => (
              <option key={r.repoId} value={r.repoId}>
                {r.fullName}
              </option>
            ))}
          </select>

          {mockMode && (
            <Badge tone="attention" className="hidden md:inline-flex">
              Mock data
            </Badge>
          )}
        </div>

        <div className="flex items-center gap-2">
          <div className="relative hidden md:block">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
            <input
              type="search"
              value={globalSearch}
              onChange={(e) => setGlobalSearch(e.target.value)}
              placeholder="Filter issues, PRs, activity…"
              aria-label="Global filter"
              className="w-56 rounded-md border border-border bg-canvas py-1 pl-8 pr-2.5 text-xs text-fg placeholder:text-fg-subtle focus:w-72"
            />
          </div>

          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "light" ? "Switch to dark theme" : "Switch to light theme"}
            className="rounded-md border border-border bg-canvas p-1.5 text-fg-muted hover:bg-canvas-inset hover:text-fg"
          >
            {theme === "light" ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
          </button>

          <Link
            href="/quarantine"
            aria-label="Quarantine notifications"
            className="relative rounded-md border border-border bg-canvas p-1.5 text-fg-muted hover:bg-canvas-inset hover:text-fg"
          >
            <Bell className="h-4 w-4" />
            {selectedRepo.quarantinedCount > 0 && (
              <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-danger px-1 text-[10px] font-semibold text-white">
                {selectedRepo.quarantinedCount}
              </span>
            )}
          </Link>

          {!mockMode && !authLoading && !authUser ? (
            <a
              href={loginUrl}
              className="rounded-md border border-border bg-fg px-2.5 py-1 text-xs font-medium text-canvas hover:opacity-90"
            >
              Sign in with GitHub
            </a>
          ) : !mockMode && authUser ? (
            <button
              type="button"
              onClick={() => void logout()}
              className="rounded-md border border-border bg-canvas px-2.5 py-1 text-xs font-medium text-fg-muted hover:text-fg"
            >
              {authUser.login} · Sign out
            </button>
          ) : (
            <Link
              href="/settings"
              aria-label="Maintainer profile and settings"
              className="flex h-7 w-7 items-center justify-center rounded-full border border-border bg-canvas text-fg-muted hover:text-fg"
            >
              <User className="h-3.5 w-3.5" />
            </Link>
          )}
        </div>
      </header>

      <div className="flex flex-1">
        {/* Sidebar */}
        <aside
          className={cn(
            "fixed inset-y-14 left-0 z-20 w-56 shrink-0 border-r border-border bg-canvas-subtle p-3 transition-transform lg:static lg:translate-x-0",
            sidebarOpen ? "translate-x-0" : "-translate-x-full"
          )}
        >
          <nav aria-label="Primary navigation" className="space-y-0.5">
            {NAV_ITEMS.map(({ href, label, icon: Icon }) => {
              const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
              return (
                <Link
                  key={href}
                  href={href}
                  onClick={() => setSidebarOpen(false)}
                  className={cn(
                    "flex items-center justify-between rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors",
                    active
                      ? "bg-canvas font-semibold text-fg shadow-sm ring-1 ring-border"
                      : "text-fg-muted hover:bg-canvas-inset hover:text-fg"
                  )}
                >
                  <span className="flex items-center gap-2">
                    <Icon className="h-4 w-4" />
                    {label}
                  </span>
                  {href === "/issues" && (
                    <span className="rounded-full bg-canvas-inset px-1.5 py-0.5 text-[10px] text-fg-muted">
                      {selectedRepo.openIssuesCount}
                    </span>
                  )}
                  {href === "/pull-requests" && (
                    <span className="rounded-full bg-canvas-inset px-1.5 py-0.5 text-[10px] text-fg-muted">
                      {selectedRepo.openPrsCount}
                    </span>
                  )}
                  {href === "/quarantine" && selectedRepo.quarantinedCount > 0 && (
                    <span className="rounded-full bg-danger-subtle px-1.5 py-0.5 text-[10px] font-semibold text-danger">
                      {selectedRepo.quarantinedCount}
                    </span>
                  )}
                </Link>
              );
            })}
          </nav>

          <div className="mt-6 rounded-md border border-border bg-canvas p-3 text-[11px] text-fg-muted">
            <p className="font-semibold text-fg">Security boundary</p>
            <p className="mt-1">
              AI proposes actions only. Deterministic backend policy controls every GitHub write.
            </p>
          </div>
        </aside>

        {/* Main Content */}
        <main className="min-w-0 flex-1 bg-canvas px-4 py-5 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-6xl">
            {!mockMode && authError && (
              <div className="mb-4 rounded-md border border-danger/40 bg-danger-subtle p-3 text-xs text-danger">
                Backend connection error: {authError}
              </div>
            )}
            {children}
          </div>
        </main>
      </div>

      {/* Toast stack */}
      <div className="fixed bottom-4 right-4 z-50 flex flex-col gap-2" aria-live="polite">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={cn(
              "flex w-80 items-start justify-between gap-2 rounded-md border bg-canvas p-3 text-xs shadow-md",
              t.tone === "danger" && "border-danger/40",
              t.tone === "warning" && "border-attention/40",
              t.tone === "success" && "border-open/40",
              t.tone === "info" && "border-border"
            )}
          >
            <div>
              <p className="font-semibold text-fg">{t.title}</p>
              {t.description && <p className="mt-0.5 text-fg-muted">{t.description}</p>}
            </div>
            <button
              type="button"
              onClick={() => dismissToast(t.id)}
              aria-label="Dismiss notification"
              className="text-fg-subtle hover:text-fg"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
