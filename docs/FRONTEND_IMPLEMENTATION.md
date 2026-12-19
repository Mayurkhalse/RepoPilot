# RepoPilot — Frontend Implementation (`frontend/`)

**Phase:** 10.1 — GitHub-Native Maintainer Dashboard UI  
**Stack:** Next.js 15 (App Router), TypeScript (strict), Tailwind CSS, Lucide Icons, React Hook Form, Zod

---

## 1. Architecture Overview

The dashboard is isolated inside `frontend/` and does not modify or bypass any backend logic, AWS IAM boundary, or GitHub App credential flow.

```text
frontend/
  .env.example
  package.json
  tsconfig.json
  tailwind.config.ts
  src/
    app/
      layout.tsx
      globals.css
      page.tsx              # Overview
      issues/page.tsx       # Issues + detail drawer
      pull-requests/page.tsx# Pull Requests + authoritative policy decision
      activity/page.tsx     # Chronological audit timeline
      quarantine/page.tsx   # Held actions + hard-floor enforcement
      policies/page.tsx     # React Hook Form + Zod editor (mock state)
      settings/page.tsx     # Safe connection, session & secret status
    components/
      layout/AppShell.tsx   # Top nav + collapsible responsive sidebar + toasts
      shared/StatusWidgets.tsx
      ui/primitives.tsx     # Button, Badge, Card, EmptyState, Skeleton, Dialog, Pagination
    hooks/useRepoPilot.tsx  # Shared repo selection, theme, toasts, mock state
    lib/
      api/client.ts         # Mock/live data provider abstraction
      mocks/data.ts         # Realistic sanitized multi-repo fixtures
      utils/                # cn() and date/SHA formatters
    types/repopilot.ts      # Types aligned with backend core/models.py
```

---

## 2. Design System (GitHub-Native)

- **Light mode default** with full **dark mode** toggle (`.dark` class on `<html>`).
- Compact GitHub Primer-inspired neutral surfaces, 1px borders, clear typography, and semantic badges:
  - Light: `#ffffff` canvas, `#f6f8fa` subtle, `#d0d7de` border, `#1f2328` text, `#0969da` accent, `#1a7f37` open/pass, `#8250df` merged, `#cf222e` danger/blocked, `#9a6700` attention/quarantine.
  - Dark: `#0d1117` canvas, `#161b22` subtle, `#30363d` border, `#e6edf3` text.
- No gradients, glowing cards, oversized KPIs, or decorative animations.

---

## 3. Data Provider & Mock/Live Separation

Controlled via `NEXT_PUBLIC_DATA_MODE` (default: `mock`; see `frontend/.env.example`):

- **`mock` mode:** Serves sanitized multi-repository fixtures from `src/lib/mocks/data.ts`. UI clearly displays a `Mock data` badge and labels mock mutations (quarantine decision, policy save, session toggles) so nothing is ever misrepresented as a live GitHub action.
- **`live` mode:** Throws `BackendNotConnectedError` until authenticated backend REST endpoints are implemented and deployed.

### Current Backend API Gap Report

The AWS SAM backend (`infra/template.yaml`) currently exposes **only** `POST /webhooks/github`. The following authenticated read/write endpoints must be implemented before switching to `NEXT_PUBLIC_DATA_MODE=live`:

| Needed Endpoint (Planned) | Purpose | Current Status |
| --- | --- | --- |
| `GET /api/repos` | List repositories bound to the authenticated maintainer | **Missing** |
| `GET /api/repos/{repoId}/issues` | Paginated issues + triage/verdict/policy state | **Missing** |
| `GET /api/repos/{repoId}/pull-requests` | PRs + classification, CI checks, SHA-bound policy decision | **Missing** |
| `GET /api/repos/{repoId}/activity` | Filtered activity timeline from DynamoDB | **Missing** |
| `GET /api/repos/{repoId}/quarantine` | Pending & hard-blocked items | **Missing** |
| `POST /api/repos/{repoId}/quarantine/{id}/decision` | Authenticated `/release` or reject (must enforce `requires_rescreen` & hard floors server-side) | **Missing** |
| `GET / PUT /api/repos/{repoId}/policy` | Read/validate/persist `holiday-mode.yml` policy overrides | **Missing** |
| `GET / PATCH /api/repos/{repoId}/session` | Read/control holiday session & notification preferences | **Missing** |

---

## 4. Security Decisions

1. **Zero secrets in browser code:** No GitHub App private keys, installation tokens, webhook secrets, or AWS credentials are referenced or stored in `NEXT_PUBLIC_*`, source files, or `localStorage`.
2. **Authoritative backend policy:** Pull Request views display `policyDecision.allowed` directly and never mark a PR mergeable based on AI recommendations.
3. **Hard security floors respected:** Quarantine items with `allowsHumanApproval: false` (e.g., `hard_floor.paths`) disable approval controls and direct the maintainer to GitHub.
4. **Input validation & XSS safety:** Policy editor uses strict Zod schemas; React escapes all rendered text (no `dangerouslySetInnerHTML`).
5. **Auth required for live mode:** Live endpoints must enforce GitHub OAuth / session auth and collaborator permission checks server-side.

---

## 5. Local Setup & Verification

```powershell
cd frontend
npm install
npm run dev        # http://localhost:3000
npm run typecheck
npm run lint
npm run build
```

Set `NEXT_PUBLIC_DATA_MODE=mock` (default) for local preview. No AWS deployment is required.

---

## 6. Frontend Data Contract (Data Needed Per Page)

Reference checklist for future backend API endpoints and UI redesigns. Fields must come from authoritative backend records — never expose secrets, private keys, installation tokens, webhook secrets, or AWS credentials.

- **Global shell (all pages):** Repository list (`repoId`, `owner`, `name`, `fullName`, `defaultBranch`, `installationId`, `connectionStatus`, `holidayModeActive`, `backOn`, `incidentLevel`, `automationMode`, `openIssuesCount`, `openPrsCount`, `pendingApprovalsCount`, `quarantinedCount`, `lastWebhookAt`).
- **Overview (`/`):** Counts (open issues, open PRs, pending approvals, quarantined actions), operating/incident level (`0`–`3`), agent write-access status (`read-only`), merge gate mode, last webhook timestamp, recent activity events, recent security/policy denials.
- **Issues (`/issues`):** `number`, `title`, `body`, `state` (`open`/`closed`), `author`, `trustTier` (`trusted`/`known`/`new`), `createdAt`, `updatedAt`, `labels`, `assignees`, `aiClassification`, `priority`, `triageStatus`, `guardVerdict` (`clean`/`suspicious`/`blocked`), `duplicateOf`, `suggestedReply` (proposal), `citedPaths`, authoritative `policyDecision` (`allowed`, `rule`, `reason`, `evaluatedAt`), `comments`, `actionHistory` (explicitly flagging `executed: true/false`).
- **Pull requests (`/pull-requests`):** `number`, `title`, `body`, `state` (`open`/`closed`/`merged`), `author`, `trustTier`, `sourceBranch`, `targetBranch`, `headSha`, `baseSha`, `prType`, `sizeTier`, `riskLevel`, `guardVerdict`, `ciStatus`, `reviewStatus`, `aiSummary` (advisory only), `aiRecommendedAction`, `riskFlags`, `protectedPathsTouched`, `files` (`filename`, `status`, `additions`, `deletions`, `protected`), `checks` (`name`, `status`, `headSha`, `durationSec`), authoritative `policyDecision` (SHA-bound), `executionHistory`.
- **Activity (`/activity`):** `timestamp`, `repoId`, `actor`, `eventType`, `outcome` (`allowed`/`denied`/`info`/`quarantined`/`error`), `target`, `summary`, `details`, `correlationId`.
- **Quarantine (`/quarantine`):** `id`, `target`, `itemType`, `itemNumber`, `proposedAction`, `actionSummary`, `proposedPayload`, `reason`, `riskFlags`, `policyRule`, `createdAt`, `status` (`pending`/`approved`/`rejected`/`hard_blocked`), `allowsHumanApproval` (false for hard security floors), `evidenceSummary`, `decidedBy`, `decidedAt`, `decisionNote`.
- **Policies (`/policies`):** `enabled`, `agentMode` (`comment_only`/`comment_and_merge`), `replyToIssues`, `requireExplicitMergeApproval`, `requireCiPass`, `maxAutoMergeLines`, `maxCommentsPerHour`, `maxLabelsPerHour`, `vetoWindowHours`, `duplicateThreshold`, `protectedPaths`, `allowDocsAutoMerge`, `allowMediumWithAck`, `blockSecuritySensitive` (hard floor, always `true`).
- **Settings (`/settings`):** Repo binding status & installation ID, holiday `sessionId`/`active`/`startedBy`/`startedAt`/`backOn`/`timezone`, notification flags (`digestIssueEnabled`, `digestEmailEnabled`, `snsAlertsEnabled`), and **boolean-only** secret/model status (`webhookSecretConfigured`, `githubAppKeyConfigured`, `bedrockModelConfigured`, `embeddingModelConfigured`).

---

## 7. Verification Notes

- TypeScript (`tsc --noEmit`), ESLint (`eslint .`), and Next.js production build (`next build`) results are recorded in the Phase 10.1 completion summary.
- Visual browser inspection across desktop (`1440px`), laptop (`1280px`), tablet (`768px`), and mobile (`375px`) has not been automated in this environment; verify interactively via `npm run dev`.
