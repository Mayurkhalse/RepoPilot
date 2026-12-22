# RepoPilot — Frontend Authentication Gap Audit

**Repository:** `C:\Users\Mayur\Desktop\NewProjects\RepoPilot`  
**Production Frontend:** `https://repopilot-pied.vercel.app/`  
**Production Backend:** `https://repopilot-mff0.onrender.com`  
**Audit Date:** 2026-12-22  
**Mode:** Strictly READ-ONLY. Zero source files modified, zero commits/pushes/deploys, zero OAuth exchanges.

---

## 1. Executive Answer

**Status: PARTIALLY IMPLEMENTED (Auth flow exists in code, NOT missing from scratch — but hidden in `mock` mode and lacks a dedicated `/login` page + global `401` handler).**

### Most Likely Root Cause of "Missing Login UI" on Vercel
In [frontend/src/lib/api/client.ts:48-54](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L48-L54):
```ts
export function getDataMode(): DataMode {
  return process.env.NEXT_PUBLIC_DATA_MODE === "live" ? "live" : "mock";
}
```
If `NEXT_PUBLIC_DATA_MODE=live` is **not set** in Vercel (or Vercel has not been rebuilt since setting it), the frontend defaults silently to `mockMode = true`:
- [AppShell.tsx:139-145](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/components/layout/AppShell.tsx#L139-L145) **hides** the `Sign in with GitHub` button whenever `mockMode` is `true`.
- All 8 pages **hide** their unauthenticated `Sign in with GitHub` prompt whenever `mockMode` is `true`.
- [AppShell.tsx:97-101](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/components/layout/AppShell.tsx#L97-L101) shows a `Mock data` badge and renders fake repositories/issues/PRs.
- [client.ts:56-58](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L56-L58) falls back `NEXT_PUBLIC_API_URL` to `http://localhost:8000` if unset.

---

## 2. Live CORS & Backend Verification

`GET https://repopilot-mff0.onrender.com/api/auth/me` with `Origin: https://repopilot-pied.vercel.app`:
- `HTTP/1.1 401 Unauthorized`
- `access-control-allow-credentials: true`
- `access-control-allow-origin: https://repopilot-pied.vercel.app`
- Body: `{"detail":"authentication_required"}`

**Conclusion:** Backend CORS, `DASHBOARD_ORIGIN`, and credentialed cookie support are **correctly configured** for `https://repopilot-pied.vercel.app`.

---

## 3. Detailed Source Audit Findings

| Area | Status | Exact File / Lines | Details |
|---|---|---|---|
| **Login button / link** | **Exists (gated on `!mockMode`)** | [AppShell.tsx:139-153](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/components/layout/AppShell.tsx#L139-L153) | Shows `Sign in with GitHub` (`<a href={loginUrl}>`) when `!mockMode && !authLoading && !authUser`; shows `{authUser.login} · Sign out` when signed in. |
| **Per-page auth gates** | **Exists (all 8 routes)** | `page.tsx`, `activity/page.tsx`, `intelligence/page.tsx`, `issues/page.tsx`, `policies/page.tsx`, `pull-requests/page.tsx`, `quarantine/page.tsx`, `settings/page.tsx` | All render `EmptyState` with `<a href={loginUrl}>Sign in with GitHub</a>` when `!mockMode && !authLoading && !authUser`. |
| **Dedicated `/login` route** | **MISSING** | `frontend/src/app/` | No `login/page.tsx`. Unauthenticated live users still see the full sidebar/topbar chrome with an empty `No repository` selector. |
| **OAuth login trigger** | **Correct** | [client.ts:97-99](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L97-L99) | `getGitHubLoginUrl()` builds `${NEXT_PUBLIC_API_URL}/api/auth/login?next=${encodeURIComponent(nextPath)}`. |
| **Return path after login** | **Hardcoded `/`** | [useRepoPilot.tsx:235](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/hooks/useRepoPilot.tsx#L235) | Always passes `getGitHubLoginUrl("/")` instead of the current route (`pathname`). |
| **Session fetch & persistence** | **Correct** | [useRepoPilot.tsx:73-104](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/hooks/useRepoPilot.tsx#L73-L104) | Calls `repoPilotApi.getMe()` with `credentials: "include"`, caches `csrfToken` in memory, then calls `listRepos()`. Handles `401` on initial load by setting `authUser = null`. |
| **Protected requests before auth** | **Safe on boot; gap on expiry** | [client.ts:66-95](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L66-L95) | Initial boot calls `getMe()` before `listRepos()`. However, `requestJson()` has **no global `401` handler** — if a session expires mid-session, pages display raw `HTTP 401` errors instead of clearing `authUser` and redirecting/prompting sign-in. |
| **Logout** | **Correct** | [useRepoPilot.tsx:183-198](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/hooks/useRepoPilot.tsx#L183-L198), [client.ts:113-116](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L113-L116) | Sends `POST /api/auth/logout` with `credentials: "include"` + `X-CSRF-Token`, clears `_csrfToken`, `authUser`, `repos`, and `selectedRepoId`. |
| **CORS & credentials** | **Correct** | [client.ts:78-83](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L78-L83) | Uses `credentials: "include"` and sends `X-CSRF-Token` on `POST`/`PUT`/`PATCH`/`DELETE`. Verified live with `access-control-allow-credentials: true`. |
| **Build-time env vars** | **Silent mock fallback** | [client.ts:48-58](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/frontend/src/lib/api/client.ts#L48-L58) | Requires `NEXT_PUBLIC_DATA_MODE=live` and `NEXT_PUBLIC_API_URL=https://repopilot-mff0.onrender.com` at **Vercel build time** (changing them requires a Vercel redeploy). |

---

## 4. Concrete Implementation Plan

1. **Immediate Vercel Fix (No code change required first):**
   - In Vercel project settings → Environment Variables:
     - `NEXT_PUBLIC_DATA_MODE=live`
     - `NEXT_PUBLIC_API_URL=https://repopilot-mff0.onrender.com`
   - Trigger a **fresh production redeploy** (because `NEXT_PUBLIC_*` variables are baked in at build time).
2. **Add a Dedicated `/login` Page (`frontend/src/app/login/page.tsx`):**
   - Clean, standalone RepoPilot login screen (without empty sidebar/repo-selector chrome) with a clear **Continue with GitHub** button pointing to `getGitHubLoginUrl(nextPath)`.
   - Hide the sidebar/topbar chrome inside `AppShell.tsx` when `!mockMode && !authLoading && !authUser` (or route directly to `/login`).
3. **Add Global `401` Session-Expiry Handler:**
   - Register an `onUnauthorized` callback in `client.ts` wired from `RepoPilotProvider` (`useRepoPilot.tsx`) so any mid-session `401` clears `_csrfToken`, `authUser`, `repos`, and prompts re-authentication cleanly.
4. **Preserve Current Route in `loginUrl`:**
   - Use `usePathname()` inside `AppShell` / pages to pass the current path to `getGitHubLoginUrl(pathname)` instead of hardcoding `"/"`.
5. **Surface OAuth Failure Feedback:**
   - Read optional `?error=...` query param on `/login` and display a safe, user-friendly retry message without exposing internal details.
