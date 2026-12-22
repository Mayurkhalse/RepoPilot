# RepoPilot — First Live Intelligence Scan Audit

**Repository Scanned:** `Mayurkhalse/repopilot-test`  
**Job ID:** `63` (`intel.repository_scan`)  
**Backend:** `https://repopilot-mff0.onrender.com`  
**Audit Date:** 2026-12-22  
**Mode:** Strictly READ-ONLY. Zero scans enqueued, zero data/code/config changed, zero secrets exposed.

---

## 1. Executive Conclusion

**The live intelligence scan worked accurately — `Mayurkhalse/repopilot-test` literally contains only ONE file (`README.md`, 16 bytes).**

The `README.md` "coupling hotspot" is a **UI/ranking artifact** caused by `analyze_architecture()` returning file nodes with `totalCoupling == 0` instead of filtering to coupled files (`totalCoupling > 0`).

---

## 2. Actual GitHub Tree vs. Scan Result

Read-only query executed:
```powershell
gh api "repos/Mayurkhalse/repopilot-test/git/trees/HEAD?recursive=1"
```

Response:
```json
{"count":1,"files":[{"path":"README.md","size":16,"type":"blob"}],"truncated":false}
```

| Metric | Actual GitHub Repo | Live Scan Result (Job #63) | Match? |
|---|---|---|---|
| Eligible files | **1** (`README.md`, 16 bytes) | **1** | **Yes (100%)** |
| GitHub tree `truncated` | `false` | N/A | **No truncation** |
| Graph nodes | 1 (`file:README.md`) | **1** | **Yes** |
| Graph edges | 0 (Markdown has no imports) | **0** | **Yes** |
| Cycles | 0 | **0** | **Yes** |
| Snapshot limits hit? | No (`max_files=100`, `max_file_bytes=100_000`, `max_total_bytes=1_500_000`) | No | **No** |

*(The persisted job record in Neon was not queried directly because no authenticated dashboard session or DB credential was provided in this read-only check.)*

---

## 3. Root Cause of `README.md` Appearing as a "Coupling Hotspot"

In [core/intelligence/knowledge.py:249-261](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/intelligence/knowledge.py#L249-L261):
```python
hotspots = sorted(
    (
        {
            "path": n.path,
            "inDegree": in_deg[n.node_id],
            "outDegree": out_deg[n.node_id],
            "totalCoupling": in_deg[n.node_id] + out_deg[n.node_id],
        }
        for n in file_nodes
    ),
    key=lambda x: int(str(x["totalCoupling"])),
    reverse=True,
)[:10]
```
There is **no filter** excluding files with `totalCoupling == 0`. Therefore `README.md` (`inDegree: 0, outDegree: 0, totalCoupling: 0`) is returned in `hotspots`.

---

## 4. Secondary Finding — Truncation Handling for Larger Repositories

In [core/github_client.py:472-512](file:///c:/Users/Mayur/Desktop/NewProjects/RepoPilot/core/github_client.py#L472-L512):
- `get_repo_source_snapshot()` did **not** truncate `repopilot-test` (only 1 file).
- However, for larger repositories (GitHub `tree_resp["truncated"] == True`, or hitting `max_files=100` / `max_total_bytes=1_500_000`), it returns a plain `dict[str, str]` without returning a `truncated`/`partial` flag. As a result, `run_repository_scan()` would mark a partial snapshot as `status: "completed"` without indicating truncation.

---

## 5. Recommended Fixes (When Ready for a Future Sprint)

1. **Filter zero-coupling files from `hotspots`:** In `core/intelligence/knowledge.py:249-261`, add `if in_deg[n.node_id] + out_deg[n.node_id] > 0` so uncoupled documentation/leaf files like `README.md` are never presented as coupling hotspots.
2. **Surface snapshot truncation metadata:** Return truncation/skipped counts (`truncated`, `skippedCount`) from `get_repo_source_snapshot()` and persist them in `INTEL#SCAN#LATEST` (e.g., `status: "completed_partial"` or `truncated: true`) so large-repo scans are accurately labeled.
3. **Add a few small Python/TS files to `Mayurkhalse/repopilot-test`** (optional, in a separate authorized test) to exercise multi-file dependency graph edges, doc coverage, and cycle detection live.
