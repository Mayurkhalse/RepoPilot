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
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from core.errors import ExternalServiceError
from core.models import FileChange


class GitHubReadClient(Protocol):
    def get_issue(self, full_name: str, number: int) -> dict[str, Any]: ...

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


def _parse_next_link(link_header: str | None) -> str | None:
    """Extract the `rel="next"` URL from a GitHub Link header, rejecting malformed values."""
    if not link_header or not link_header.strip():
        return None
    if 'rel="next"' not in link_header.lower():
        return None
    match = _NEXT_LINK_RE.search(link_header)
    if not match:
        raise ExternalServiceError("Malformed GitHub Link header for rel='next'")
    next_url = match.group(1).strip()
    parsed = urlparse(next_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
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
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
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
            if resp.status_code in {403, 429} and (
                resp.status_code == 429 or resp.headers.get("x-ratelimit-remaining") == "0"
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
        files: list[FileChange] = []
        seen_urls: set[str] = set()
        next_url: str | None = f"/repos/{full_name}/pulls/{number}/files"
        params: dict[str, Any] | None = {"per_page": bounded_per_page, "page": 1}

        for page_num in range(1, bounded_max_pages + 1):
            if next_url is None:
                break
            req_key = f"{next_url}|{params}" if params else next_url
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
            parsed_next = _parse_next_link(link_header)
            if parsed_next:
                next_url = parsed_next
                params = None
            elif len(data) == bounded_per_page:
                next_url = f"/repos/{full_name}/pulls/{number}/files"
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

    def get_combined_ci_status(self, full_name: str, head_sha: str) -> str:
        data = self._request("GET", f"/repos/{full_name}/commits/{head_sha}/check-runs")
        runs = data.get("check_runs", [])
        if not runs:
            return "error"
        conclusions = [r.get("conclusion") for r in runs]
        if any(c in {"failure", "cancelled", "timed_out", "action_required"} for c in conclusions):
            return "fail"
        if all(c in {"success", "neutral", "skipped"} for c in conclusions):
            return "pass"
        return "error"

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
