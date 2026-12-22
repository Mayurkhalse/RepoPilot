"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  MOCK_POLICIES,
  MOCK_QUARANTINE,
  MOCK_REPOS,
  MOCK_SESSIONS,
} from "@/lib/mocks/data";
import { usePathname, useRouter } from "next/navigation";
import {
  ApiError,
  buildExpiredLoginPath,
  getGitHubLoginUrl,
  isMockMode,
  repoPilotApi,
  resetUnauthorizedNotification,
  setUnauthorizedHandler,
  type AuthUser,
} from "@/lib/api/client";
import type { PolicyConfig, QuarantineItem, Repo, SessionInfo } from "@/types/repopilot";

interface ToastMessage {
  id: string;
  title: string;
  description?: string;
  tone: "info" | "success" | "warning" | "danger";
}

interface RepoPilotContextValue {
  repos: Repo[];
  selectedRepo: Repo;
  setSelectedRepoId: (repoId: string) => void;
  authUser: AuthUser | null;
  authLoading: boolean;
  authError: string | null;
  loginUrl: string;
  logout: () => Promise<void>;
  theme: "light" | "dark";
  toggleTheme: () => void;
  mockMode: boolean;
  globalSearch: string;
  setGlobalSearch: (q: string) => void;
  policies: Record<string, PolicyConfig>;
  updatePolicyLocal: (repoId: string, policy: PolicyConfig) => void;
  quarantineItems: QuarantineItem[];
  recordQuarantineDecisionLocal: (
    itemId: string,
    decision: "approved" | "rejected",
    note: string
  ) => void;
  sessions: Record<string, SessionInfo>;
  updateSessionLocal: (repoId: string, patch: Partial<SessionInfo>) => void;
  toasts: ToastMessage[];
  pushToast: (toast: Omit<ToastMessage, "id">) => void;
  dismissToast: (id: string) => void;
}

const RepoPilotContext = createContext<RepoPilotContextValue | null>(null);

export function RepoPilotProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const redirectInFlightRef = useRef(false);
  const mockMode = isMockMode();
  const [repos, setRepos] = useState<Repo[]>(mockMode ? MOCK_REPOS : []);
  const [selectedRepoId, setSelectedRepoId] = useState<string>(
    mockMode ? (MOCK_REPOS[0]?.repoId ?? "") : ""
  );
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authLoading, setAuthLoading] = useState<boolean>(!mockMode);
  const [authError, setAuthError] = useState<string | null>(null);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [globalSearch, setGlobalSearch] = useState("");
  const [policies, setPolicies] = useState<Record<string, PolicyConfig>>(
    mockMode ? MOCK_POLICIES : {}
  );
  const [quarantineItems, setQuarantineItems] = useState<QuarantineItem[]>(
    mockMode ? MOCK_QUARANTINE : []
  );
  const [sessions, setSessions] = useState<Record<string, SessionInfo>>(
    mockMode ? MOCK_SESSIONS : {}
  );
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  const currentRoute = useMemo(() => {
    const base = pathname || "/";
    if (typeof window === "undefined") return base;
    return `${base}${window.location.search || ""}`;
  }, [pathname]);

  useEffect(() => {
    if (mockMode) return;
    if (authUser) {
      redirectInFlightRef.current = false;
      resetUnauthorizedNotification();
    }
  }, [mockMode, authUser]);

  useEffect(() => {
    if (mockMode) return;
    setUnauthorizedHandler(() => {
      setAuthUser(null);
      setRepos([]);
      setSelectedRepoId("");
      setAuthError("Your session expired. Please sign in again.");
      const target = buildExpiredLoginPath(
        typeof window !== "undefined"
          ? `${window.location.pathname}${window.location.search || ""}`
          : pathname || "/"
      );
      if (target && !redirectInFlightRef.current) {
        redirectInFlightRef.current = true;
        router.replace(target);
      }
    });
    return () => setUnauthorizedHandler(null);
  }, [mockMode, pathname, router]);

  useEffect(() => {
    if (mockMode) return;
    let cancelled = false;
    (async () => {
      setAuthLoading(true);
      setAuthError(null);
      try {
        const user = await repoPilotApi.getMe();
        if (cancelled) return;
        setAuthUser(user);
        const liveRepos = await repoPilotApi.listRepos();
        if (cancelled) return;
        setRepos(liveRepos);
        if (liveRepos[0]) {
          setSelectedRepoId((prev) => prev || liveRepos[0]!.repoId);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) {
          setAuthUser(null);
          setRepos([]);
        } else {
          setAuthError(err instanceof Error ? err.message : "Failed to connect to backend API");
        }
      } finally {
        if (!cancelled) setAuthLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [mockMode]);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "dark") {
      root.classList.add("dark");
    } else {
      root.classList.remove("dark");
    }
  }, [theme]);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const pushToast = useCallback(
    (toast: Omit<ToastMessage, "id">) => {
      const id = `toast-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      setToasts((prev) => [...prev, { ...toast, id }]);
      setTimeout(() => dismissToast(id), 4500);
    },
    [dismissToast]
  );

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "light" ? "dark" : "light"));
  }, []);

  const updatePolicyLocal = useCallback(
    (repoId: string, policy: PolicyConfig) => {
      setPolicies((prev) => ({ ...prev, [repoId]: policy }));
      pushToast({
        tone: "info",
        title: "Policy saved in local mock state",
        description: "No AWS/backend policy endpoint is deployed yet.",
      });
    },
    [pushToast]
  );

  const recordQuarantineDecisionLocal = useCallback(
    (itemId: string, decision: "approved" | "rejected", note: string) => {
      setQuarantineItems((prev) =>
        prev.map((item) => {
          if (item.id !== itemId || !item.allowsHumanApproval) return item;
          return {
            ...item,
            status: decision,
            decidedBy: "mayur (mock)",
            decidedAt: new Date().toISOString(),
            decisionNote: note,
          };
        })
      );
      pushToast({
        tone: decision === "approved" ? "warning" : "info",
        title: `Recorded ${decision} decision (mock mode)`,
        description: "No GitHub write or merge action was executed.",
      });
    },
    [pushToast]
  );

  const updateSessionLocal = useCallback(
    (repoId: string, patch: Partial<SessionInfo>) => {
      setSessions((prev) => {
        const current = prev[repoId] ?? MOCK_SESSIONS["842103941"];
        if (!current) return prev;
        return { ...prev, [repoId]: { ...current, ...patch } };
      });
      pushToast({
        tone: "info",
        title: "Session preference updated (mock mode)",
        description: "Connect live backend endpoints to persist changes in DynamoDB.",
      });
    },
    [pushToast]
  );

  const logout = useCallback(async () => {
    if (mockMode) return;
    try {
      await repoPilotApi.logout();
      setAuthUser(null);
      setRepos([]);
      setSelectedRepoId("");
      pushToast({ tone: "info", title: "Signed out" });
    } catch (err) {
      pushToast({
        tone: "danger",
        title: "Sign-out failed",
        description: err instanceof Error ? err.message : "Unknown error",
      });
    }
  }, [mockMode, pushToast]);

  const emptyRepoFallback = useMemo<Repo>(
    () => ({
      repoId: "",
      owner: "",
      name: "No repository",
      fullName: "No repository connected",
      defaultBranch: "main",
      installationId: 0,
      connectionStatus: "unverified",
      holidayModeActive: false,
      backOn: null,
      incidentLevel: 0,
      automationMode: "comment_only",
      openIssuesCount: 0,
      openPrsCount: 0,
      pendingApprovalsCount: 0,
      quarantinedCount: 0,
      lastWebhookAt: "",
    }),
    []
  );

  const selectedRepo = useMemo(
    () => repos.find((r) => r.repoId === selectedRepoId) ?? repos[0] ?? emptyRepoFallback,
    [repos, selectedRepoId, emptyRepoFallback]
  );

  const value = useMemo<RepoPilotContextValue>(
    () => ({
      repos,
      selectedRepo,
      setSelectedRepoId,
      authUser,
      authLoading,
      authError,
      loginUrl: getGitHubLoginUrl(currentRoute),
      logout,
      theme,
      toggleTheme,
      mockMode,
      globalSearch,
      setGlobalSearch,
      policies,
      updatePolicyLocal,
      quarantineItems,
      recordQuarantineDecisionLocal,
      sessions,
      updateSessionLocal,
      toasts,
      pushToast,
      dismissToast,
    }),
    [
      repos,
      selectedRepo,
      authUser,
      authLoading,
      authError,
      currentRoute,
      logout,
      theme,
      mockMode,
      toggleTheme,
      globalSearch,
      policies,
      updatePolicyLocal,
      quarantineItems,
      recordQuarantineDecisionLocal,
      sessions,
      updateSessionLocal,
      toasts,
      pushToast,
      dismissToast,
    ]
  );

  return <RepoPilotContext.Provider value={value}>{children}</RepoPilotContext.Provider>;
}

export function useRepoPilot(): RepoPilotContextValue {
  const ctx = useContext(RepoPilotContext);
  if (!ctx) throw new Error("useRepoPilot must be used inside RepoPilotProvider");
  return ctx;
}
