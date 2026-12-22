"""GitHub App authentication and REST API client abstraction.

Separates read-only and write-capable protocols so agent components only ever
receive a `GitHubReadClient` while executors receive `GitHubWriteClient`.
"""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from core.errors import ExternalServiceError
from core.models import FileChange


class BranchNotFoundError(ExternalServiceError):
    """Raised when GitHub explicitly returns HTTP 404 for a branch ref."""


class GitHubReadClient(Protocol):
    def get_issue(self, full_name: str, number: int) -> dict[str, Any]: ...

    def get_pull_request(self, full_name: str, number: int) -> dict[str, Any]: ...

    def get_pr_files(self, full_name: str, number: int) -> list[FileChange]: ...

    def get_user_permission(self, full_name: str, username: str) -> str: ...

    def get_combined_ci_status(self, full_name: str, head_sha: str) -> str: ...


class GitHubWriteClient(GitHubReadClient, Protocol):
    def post_comment(self, full_name: str, number: int, body: str) -> dict[str, Any]: ...

    def add_labels(self, full_name: str, number: int, labels: list[str]) -> list[str]: ...

    def create_issue(self, full_name: str, title: str, body: str) -> dict[str, Any]: ...

    def merge_pull_request(
        self,
        full_name: str,
        number: int,
        *,
        expected_sha: str,
        method: str = "squash",
        commit_title: str = "",
    ) -> dict[str, Any]: ...


_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"', re.IGNORECASE)
_PR_FILES_PER_PAGE = 100
_PR_FILES_MAX_PAGES = 30  # GitHub hard cap: 3,000 files per PR
_CHECK_RUNS_PER_PAGE = 100
_CHECK_RUNS_MAX_PAGES = 10  # Cap at 1,000 check runs per commit; fail closed if exceeded


def _validate_next_url(
    next_url: str,
    *,
    base_url: str,
    expected_path: str,
) -> str:
    """Strictly validate a pagination URL against the trusted API base URL and path."""
    base = urlparse(base_url)
    parsed = urlparse(next_url)

    # Require HTTPS (never downgrade scheme)
    if parsed.scheme.lower() != "https" or base.scheme.lower() != "https":
        raise ExternalServiceError(f"Insecure pagination URL scheme rejected: {next_url}")

    # Reject userinfo (e.g. https://api.github.com@evil.example/) and fragments
    if parsed.username is not None or parsed.password is not None:
        raise ExternalServiceError("Pagination URL must not contain userinfo")
    if parsed.fragment:
        raise ExternalServiceError("Pagination URL must not contain a fragment")

    # Require exact hostname match (prevents suffix tricks like api.github.com.evil.example)
    parsed_host = (parsed.hostname or "").lower()
    base_host = (base.hostname or "").lower()
    if not parsed_host or parsed_host != base_host:
        raise ExternalServiceError(
            f"Untrusted pagination hostname '{parsed_host}' (expected '{base_host}')"
        )

    # Require exact port match (default 443 for https)
    parsed_port = parsed.port if parsed.port is not None else 443
    base_port = base.port if base.port is not None else 443
    if parsed_port != base_port:
        raise ExternalServiceError(
            f"Untrusted pagination port '{parsed_port}' (expected '{base_port}')"
        )

    # Require exact repository & endpoint path boundary
    base_prefix = base.path.rstrip("/")
    allowed_path = f"{base_prefix}{expected_path}"
    if parsed.path != allowed_path:
        raise ExternalServiceError(
            f"Unexpected pagination path '{parsed.path}' (expected '{allowed_path}')"
        )

    return next_url


def _canonical_pagination_key(url: str, params: dict[str, Any] | None = None) -> str:
    """Build a canonical key insensitive to query parameter ordering."""
    parsed = urlparse(url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if params:
        pairs.extend((str(k), str(v)) for k, v in params.items())
    canonical_query = urlencode(sorted(pairs))
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    host = (parsed.hostname or "").lower()
    return f"{parsed.scheme.lower()}://{host}:{port}{parsed.path}?{canonical_query}"


def _parse_next_link(
    link_header: str | None,
    *,
    base_url: str = "https://api.github.com",
    expected_path: str = "",
) -> str | None:
    """Extract and strictly validate the `rel="next"` URL from a GitHub Link header."""
    if not link_header or not link_header.strip():
        return None
    if 'rel="next"' not in link_header.lower():
        return None
    match = _NEXT_LINK_RE.search(link_header)
    if not match:
        raise ExternalServiceError("Malformed GitHub Link header for rel='next'")
    next_url = match.group(1).strip()
    if expected_path:
        return _validate_next_url(next_url, base_url=base_url, expected_path=expected_path)
    parsed = urlparse(next_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ExternalServiceError(f"Invalid pagination URL in Link header: {next_url}")
    return next_url


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def create_github_app_jwt(app_id: str, private_key_pem: str, *, ttl_seconds: int = 540) -> str:
    """Sign a short-lived RS256 JWT for GitHub App authentication."""
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 60, "exp": now + ttl_seconds, "iss": str(app_id)}
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode())}"
    )
    key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ExternalServiceError("GitHub App private key must be an RSA key for RS256 signing")
    signature = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64url(signature)}"


class GitHubRESTClient:
    """Real GitHub REST API v3 client using httpx with explicit timeouts."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://api.github.com",
        timeout_seconds: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=timeout_seconds,
            transport=transport,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "RepoPilot/0.1",
            },
        )

    def _request_response(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = self._client.request(method, path, **kwargs)
            if 300 <= resp.status_code < 400:
                raise ExternalServiceError(
                    f"Unexpected redirect (HTTP {resp.status_code}) on {method} {path}; "
                    "refusing to forward credentials"
                )
            if resp.status_code in {403, 429} and (
                resp.status_code == 429
                or resp.headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in {k.lower() for k in resp.headers}
            ):
                raise ExternalServiceError(
                    f"GitHub API rate limit hit on {method} {path} (HTTP {resp.status_code})"
                )
            resp.raise_for_status()
            return resp
        except ExternalServiceError:
            raise
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"GitHub API {method} {path} failed: {exc}") from exc

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = self._request_response(method, path, **kwargs)
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    def get_issue(self, full_name: str, number: int) -> dict[str, Any]:
        return dict(self._request("GET", f"/repos/{full_name}/issues/{number}"))

    def get_pull_request(self, full_name: str, number: int) -> dict[str, Any]:
        return dict(self._request("GET", f"/repos/{full_name}/pulls/{number}"))

    def get_pr_files(
        self,
        full_name: str,
        number: int,
        *,
        per_page: int = _PR_FILES_PER_PAGE,
        max_pages: int = _PR_FILES_MAX_PAGES,
    ) -> list[FileChange]:
        """Fetch every PR file across all GitHub API pages (fail closed on errors/caps)."""
        bounded_per_page = max(1, min(100, int(per_page)))
        bounded_max_pages = max(1, int(max_pages))
        expected_path = f"/repos/{full_name}/pulls/{number}/files"
        files: list[FileChange] = []
        seen_urls: set[str] = set()
        next_url: str | None = expected_path
        params: dict[str, Any] | None = {"per_page": bounded_per_page, "page": 1}

        for page_num in range(1, bounded_max_pages + 1):
            if next_url is None:
                break
            req_key = _canonical_pagination_key(
                next_url if next_url.startswith("http") else f"{self._base_url}{next_url}",
                params,
            )
            if req_key in seen_urls:
                raise ExternalServiceError("Pagination loop detected while fetching PR files")
            seen_urls.add(req_key)

            resp = self._request_response("GET", next_url, params=params)
            data = resp.json()
            if not isinstance(data, list):
                raise ExternalServiceError(
                    f"Unexpected non-list response for PR files page {page_num}"
                )
            for entry in data:
                if not isinstance(entry, dict) or "filename" not in entry:
                    raise ExternalServiceError(f"Malformed PR file entry on page {page_num}")
                files.append(
                    FileChange(
                        filename=str(entry["filename"]),
                        status=entry.get("status", "modified"),
                        additions=int(entry.get("additions", 0)),
                        deletions=int(entry.get("deletions", 0)),
                        previous_filename=entry.get("previous_filename"),
                    )
                )

            link_header = resp.headers.get("Link") or resp.headers.get("link")
            parsed_next = _parse_next_link(
                link_header,
                base_url=self._base_url,
                expected_path=expected_path,
            )
            if parsed_next:
                next_url = parsed_next
                params = None
            elif len(data) == bounded_per_page:
                next_url = expected_path
                params = {"per_page": bounded_per_page, "page": page_num + 1}
            else:
                next_url = None
                break
        else:
            if next_url is not None:
                raise ExternalServiceError(
                    f"PR #{number} exceeded pagination cap ({bounded_max_pages} pages); "
                    "failing closed"
                )

        files.sort(key=lambda fc: (fc.filename, fc.previous_filename or ""))
        return files

    def get_user_permission(self, full_name: str, username: str) -> str:
        data = self._request("GET", f"/repos/{full_name}/collaborators/{username}/permission")
        return str(data.get("permission", "none")).lower()

    def get_combined_ci_status(
        self,
        full_name: str,
        head_sha: str,
        *,
        per_page: int = _CHECK_RUNS_PER_PAGE,
        max_pages: int = _CHECK_RUNS_MAX_PAGES,
    ) -> str:
        bounded_per_page = max(1, min(100, int(per_page)))
        bounded_max_pages = max(1, int(max_pages))
        expected_path = f"/repos/{full_name}/commits/{head_sha}/check-runs"
        runs: list[Any] = []
        seen_urls: set[str] = set()
        next_url: str | None = expected_path
        params: dict[str, Any] | None = {"per_page": bounded_per_page, "page": 1}
        reported_total: int | None = None

        try:
            for _page_num in range(1, bounded_max_pages + 1):
                if next_url is None:
                    break
                req_key = _canonical_pagination_key(
                    next_url if next_url.startswith("http") else f"{self._base_url}{next_url}",
                    params,
                )
                if req_key in seen_urls:
                    return "error"
                seen_urls.add(req_key)

                resp = self._request_response("GET", next_url, params=params)
                checks_data = resp.json()
                if not isinstance(checks_data, dict):
                    return "error"
                page_runs = checks_data.get("check_runs", [])
                if not isinstance(page_runs, list):
                    return "error"
                if "total_count" in checks_data:
                    raw_total = checks_data["total_count"]
                    if isinstance(raw_total, bool) or not isinstance(raw_total, int):
                        return "error"
                    reported_total = (
                        raw_total if reported_total is None else max(reported_total, raw_total)
                    )
                runs.extend(page_runs)

                link_header = resp.headers.get("Link") or resp.headers.get("link")
                parsed_next = _parse_next_link(
                    link_header,
                    base_url=self._base_url,
                    expected_path=expected_path,
                )
                if parsed_next:
                    next_url = parsed_next
                    params = None
                else:
                    next_url = None
                    break
            else:
                if next_url is not None:
                    return "error"

            if reported_total is not None and len(runs) < reported_total:
                return "error"

            status_data = self._request("GET", f"/repos/{full_name}/commits/{head_sha}/status")
        except (ExternalServiceError, ValueError):
            return "error"

        statuses = status_data.get("statuses", []) if isinstance(status_data, dict) else []
        if not isinstance(statuses, list):
            return "error"
        legacy_state = str(status_data.get("state") or "").lower() if statuses else ""

        # Missing both check runs and legacy commit statuses must never pass.
        if not runs and not statuses:
            return "error"

        # Any failing check run or legacy commit status fails CI.
        failing = {"failure", "cancelled", "timed_out", "action_required"}
        if any(r.get("conclusion") in failing for r in runs if isinstance(r, dict)):
            return "fail"
        if legacy_state in {"failure", "error"}:
            return "fail"

        # Any incomplete/pending check run or legacy status must never pass.
        passing = {"success", "neutral", "skipped"}
        for run in runs:
            if not isinstance(run, dict):
                return "error"
            if run.get("status") != "completed" or run.get("conclusion") not in passing:
                return "pending"
        if statuses and legacy_state != "success":
            return "pending" if legacy_state == "pending" else "error"

        return "pass"

    def post_comment(self, full_name: str, number: int, body: str) -> dict[str, Any]:
        return dict(
            self._request(
                "POST", f"/repos/{full_name}/issues/{number}/comments", json={"body": body}
            )
        )

    def add_labels(self, full_name: str, number: int, labels: list[str]) -> list[str]:
        data = self._request(
            "POST", f"/repos/{full_name}/issues/{number}/labels", json={"labels": labels}
        )
        return [str(lbl.get("name", "")) for lbl in data]

    def create_issue(self, full_name: str, title: str, body: str) -> dict[str, Any]:
        return dict(
            self._request("POST", f"/repos/{full_name}/issues", json={"title": title, "body": body})
        )

    def list_issues(
        self, full_name: str, *, state: str = "all", per_page: int = 30, page: int = 1
    ) -> list[dict[str, Any]]:
        bounded = max(1, min(100, int(per_page)))
        bounded_page = max(1, int(page))
        data = self._request(
            "GET",
            f"/repos/{full_name}/issues",
            params={
                "state": state,
                "per_page": bounded,
                "page": bounded_page,
                "sort": "created",
                "direction": "desc",
            },
        )
        if not isinstance(data, list):
            return []
        return [dict(item) for item in data if isinstance(item, dict)]

    def merge_pull_request(
        self,
        full_name: str,
        number: int,
        *,
        expected_sha: str,
        method: str = "squash",
        commit_title: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"sha": expected_sha, "merge_method": method}
        if commit_title:
            payload["commit_title"] = commit_title
        return dict(self._request("PUT", f"/repos/{full_name}/pulls/{number}/merge", json=payload))

    def get_repo_source_snapshot_with_meta(
        self,
        full_name: str,
        ref: str,
        *,
        max_files: int = 100,
        max_file_bytes: int = 100_000,
        max_total_bytes: int = 1_500_000,
    ) -> dict[str, Any]:
        """Fetch a bounded read-only source snapshot along with completeness metadata.

        Returns a dict with:
        - `files`: dict[str, str]
        - `complete`: bool
        - `partial`: bool
        - `tree_truncated`: bool
        - `max_files_reached`: bool
        - `max_bytes_reached`: bool
        - `eligible_files`: int
        - `fetched_files`: int
        - `skipped_files`: int
        - `skip_reasons`: dict[str, int]
        """
        allowed_exts = frozenset(
            {
                ".py",
                ".ts",
                ".tsx",
                ".js",
                ".jsx",
                ".go",
                ".rs",
                ".java",
                ".toml",
                ".json",
                ".yaml",
                ".yml",
                ".md",
            }
        )
        excluded_dirs = frozenset(
            {
                ".git",
                "node_modules",
                ".venv",
                "venv",
                "__pycache__",
                "dist",
                "build",
                ".next",
                "target",
                "vendor",
            }
        )
        tree_resp = self._request("GET", f"/repos/{full_name}/git/trees/{ref}?recursive=1")
        if not isinstance(tree_resp, dict):
            return {
                "files": {},
                "complete": False,
                "partial": True,
                "tree_truncated": False,
                "max_files_reached": False,
                "max_bytes_reached": False,
                "eligible_files": 0,
                "fetched_files": 0,
                "skipped_files": 0,
                "skip_reasons": {"invalid_tree_response": 1},
            }
        tree_truncated = bool(tree_resp.get("truncated", False))
        entries = tree_resp.get("tree")
        if not isinstance(entries, list):
            return {
                "files": {},
                "complete": False,
                "partial": True,
                "tree_truncated": tree_truncated,
                "max_files_reached": False,
                "max_bytes_reached": False,
                "eligible_files": 0,
                "fetched_files": 0,
                "skipped_files": 0,
                "skip_reasons": {"invalid_tree_entries": 1},
            }

        files: dict[str, str] = {}
        skip_reasons: dict[str, int] = {}

        def _skip(reason: str) -> None:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

        eligible_files = 0
        max_files_reached = False
        max_bytes_reached = False
        total_bytes = 0
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "blob":
                continue
            path = str(entry.get("path") or "")
            if not path or path.startswith(("/", "\\")) or "\\" in path or ".." in path.split("/"):
                _skip("unsafe_path")
                continue
            parts = path.split("/")
            if any(part in excluded_dirs for part in parts[:-1]):
                _skip("excluded_dir")
                continue
            lower_name = parts[-1].lower()
            if not any(lower_name.endswith(ext) for ext in allowed_exts):
                _skip("unsupported_extension")
                continue
            eligible_files += 1
            size = int(entry.get("size") or 0)
            if size <= 0:
                _skip("empty_file")
                continue
            if size > max_file_bytes:
                _skip("file_too_large")
                continue
            if len(files) >= max_files:
                max_files_reached = True
                _skip("max_files_limit")
                continue
            if total_bytes >= max_total_bytes or total_bytes + size > max_total_bytes:
                max_bytes_reached = True
                _skip("max_total_bytes_limit")
                continue
            blob = self._request("GET", f"/repos/{full_name}/contents/{path}?ref={ref}")
            if not isinstance(blob, dict) or blob.get("encoding") != "base64":
                _skip("unreadable_blob")
                continue
            raw_b64 = str(blob.get("content") or "")
            try:
                raw_bytes = base64.b64decode(raw_b64)
            except ValueError:
                _skip("invalid_base64")
                continue
            if len(raw_bytes) > max_file_bytes:
                _skip("file_too_large")
                continue
            if total_bytes + len(raw_bytes) > max_total_bytes:
                max_bytes_reached = True
                _skip("max_total_bytes_limit")
                continue
            try:
                files[path] = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                _skip("non_utf8")
                continue
            total_bytes += len(raw_bytes)

        skipped_files = sum(skip_reasons.values())
        partial = bool(
            tree_truncated
            or max_files_reached
            or max_bytes_reached
            or skip_reasons.get("file_too_large", 0) > 0
            or skip_reasons.get("unreadable_blob", 0) > 0
        )
        return {
            "files": files,
            "complete": not partial,
            "partial": partial,
            "tree_truncated": tree_truncated,
            "max_files_reached": max_files_reached,
            "max_bytes_reached": max_bytes_reached,
            "eligible_files": eligible_files,
            "fetched_files": len(files),
            "skipped_files": skipped_files,
            "skip_reasons": skip_reasons,
        }

    def get_repo_source_snapshot(
        self,
        full_name: str,
        ref: str,
        *,
        max_files: int = 100,
        max_file_bytes: int = 100_000,
        max_total_bytes: int = 1_500_000,
    ) -> dict[str, str]:
        """Backwards-compatible wrapper returning only the fetched `{path: content}` map."""
        snap = self.get_repo_source_snapshot_with_meta(
            full_name,
            ref,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
        return dict(snap["files"])

    def get_branch_sha(self, full_name: str, branch: str) -> str:
        """Return the current commit SHA at `refs/heads/{branch}` (404 -> BranchNotFoundError)."""
        raw_resp = self._request_response("GET", f"/repos/{full_name}/git/ref/heads/{branch}")
        if raw_resp.status_code == 404:
            raise BranchNotFoundError(f"branch_not_found:{branch}")
        if raw_resp.status_code >= 400:
            raise ExternalServiceError(
                f"GitHub get_branch_sha failed ({raw_resp.status_code}) for {branch}"
            )
        resp = raw_resp.json()
        if not isinstance(resp, dict):
            raise ExternalServiceError(f"Unexpected branch ref response for {branch}")
        obj = resp.get("object")
        if not isinstance(obj, dict) or not obj.get("sha"):
            raise ExternalServiceError(f"Missing SHA for branch {branch}")
        return str(obj["sha"])

    def get_file_sha(self, full_name: str, path: str, ref: str) -> str | None:
        """Return blob SHA for `path` at `ref`, or None if file does not exist (404)."""
        resp = self._request_response("GET", f"/repos/{full_name}/contents/{path}?ref={ref}")
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise ExternalServiceError(
                f"GitHub get_file_sha failed ({resp.status_code}) for {path}"
            )
        data = resp.json()
        if isinstance(data, dict) and data.get("sha"):
            return str(data["sha"])
        return None

    def create_branch(self, full_name: str, branch_name: str, base_sha: str) -> dict[str, Any]:
        """Create a dedicated branch `refs/heads/{branch_name}` pointing at `base_sha`."""
        return dict(
            self._request(
                "POST",
                f"/repos/{full_name}/git/refs",
                json={"ref": f"refs/heads/{branch_name}", "sha": base_sha},
            )
        )

    def commit_file_change(
        self,
        full_name: str,
        *,
        path: str,
        content: str,
        message: str,
        branch: str,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a single file on `branch` via GitHub Contents API."""
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        body: dict[str, Any] = {"message": message, "content": encoded, "branch": branch}
        if sha:
            body["sha"] = sha
        return dict(self._request("PUT", f"/repos/{full_name}/contents/{path}", json=body))

    def find_open_pr_by_head(self, full_name: str, head_ref: str) -> dict[str, Any] | None:
        """Find an existing open PR for `head_ref` (`owner:branch`) for idempotent retries."""
        resp = self._request(
            "GET",
            f"/repos/{full_name}/pulls?state=open&head={head_ref}",
        )
        if isinstance(resp, list) and resp:
            first = resp[0]
            if isinstance(first, dict):
                return first
        return None

    def create_pull_request(
        self,
        full_name: str,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
    ) -> dict[str, Any]:
        """Open a pull request from `head` into `base` (never merges automatically)."""
        return dict(
            self._request(
                "POST",
                f"/repos/{full_name}/pulls",
                json={"title": title, "body": body, "head": head, "base": base},
            )
        )

    def close(self) -> None:
        self._client.close()


def mint_installation_token(
    app_id: str,
    private_key_pem: str,
    installation_id: int,
    *,
    permissions: dict[str, str] | None = None,
    base_url: str = "https://api.github.com",
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Exchange a GitHub App JWT for a narrowly scoped installation token."""
    app_jwt = create_github_app_jwt(app_id, private_key_pem)
    body: dict[str, Any] = {}
    if permissions:
        body["permissions"] = permissions
    try:
        with httpx.Client(base_url=base_url, timeout=15.0, transport=transport) as client:
            resp = client.post(
                f"/app/installations/{installation_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json=body,
            )
            resp.raise_for_status()
            token = resp.json().get("token")
            if not token:
                raise ExternalServiceError("GitHub installation token response missing 'token'")
            return str(token)
    except httpx.HTTPError as exc:
        raise ExternalServiceError(f"Failed to mint installation token: {exc}") from exc
