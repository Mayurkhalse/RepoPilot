"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import {
  MOCK_POLICIES,
  MOCK_QUARANTINE,
  MOCK_REPOS,
  MOCK_SESSIONS,
} from "@/lib/mocks/data";
import { isMockMode } from "@/lib/api/client";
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
  const [selectedRepoId, setSelectedRepoId] = useState<string>(MOCK_REPOS[0]?.repoId ?? "");
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [globalSearch, setGlobalSearch] = useState("");
  const [policies, setPolicies] = useState<Record<string, PolicyConfig>>(MOCK_POLICIES);
  const [quarantineItems, setQuarantineItems] = useState<QuarantineItem[]>(MOCK_QUARANTINE);
  const [sessions, setSessions] = useState<Record<string, SessionInfo>>(MOCK_SESSIONS);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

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

  const selectedRepo = useMemo(
    () => MOCK_REPOS.find((r) => r.repoId === selectedRepoId) ?? MOCK_REPOS[0]!,
    [selectedRepoId]
  );

  const value = useMemo<RepoPilotContextValue>(
    () => ({
      repos: MOCK_REPOS,
      selectedRepo,
      setSelectedRepoId,
      theme,
      toggleTheme,
      mockMode: isMockMode(),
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
      selectedRepo,
      theme,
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
