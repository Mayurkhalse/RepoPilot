"""Isolated Sandbox Runner (F12) & Multi-Language / Forge Adapters (F21).

SECURITY NOTE: This runner enforces **application-level** restrictions only (temporary
workspace, allowlisted env vars, path-traversal guard, allowlisted argv, shell=False,
timeout, cancellation). It does **NOT** provide OS-level isolation (no Bubblewrap/cgroups,
AppContainer/Job Objects, or Seatbelt). Therefore non-syntax execution is disabled by default
(`SANDBOX_EXECUTION_ENABLED=false`); only Python `syntax` (`py_compile`) runs without opt-in.
"""

from __future__ import annotations

import os
import subprocess  # noqa: S404 - used strictly with explicit argv allowlist, never shell=True
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

_SAFE_ENV_KEYS = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"})
_MAX_OUTPUT_CHARS = 4096


@dataclass(frozen=True)
class LanguageAdapter:
    language: str
    extensions: tuple[str, ...]
    verify_commands: dict[str, tuple[str, ...]]


LANGUAGE_ADAPTERS: dict[str, LanguageAdapter] = {
    "python": LanguageAdapter(
        language="python",
        extensions=(".py",),
        verify_commands={
            "syntax": (sys.executable, "-m", "py_compile"),
            "pytest": (sys.executable, "-m", "pytest", "-q"),
            "ruff": ("ruff", "check", "."),
        },
    ),
    "javascript": LanguageAdapter(
        language="javascript",
        extensions=(".js", ".jsx", ".ts", ".tsx", ".mjs"),
        verify_commands={
            "lint": ("npm", "run", "lint"),
            "typecheck": ("npm", "run", "typecheck"),
            "test": ("npm", "test", "--", "--watchAll=false"),
        },
    ),
    "go": LanguageAdapter(
        language="go",
        extensions=(".go",),
        verify_commands={
            "vet": ("go", "vet", "./..."),
            "test": ("go", "test", "./..."),
        },
    ),
    "rust": LanguageAdapter(
        language="rust",
        extensions=(".rs",),
        verify_commands={
            "check": ("cargo", "check"),
            "test": ("cargo", "test"),
        },
    ),
    "java": LanguageAdapter(
        language="java",
        extensions=(".java", ".kt"),
        verify_commands={
            "test": ("mvn", "-q", "test"),
        },
    ),
}


def detect_languages(file_paths: list[str]) -> list[str]:
    """Detect supported languages from repository file paths."""
    found: set[str] = set()
    for p in file_paths:
        ext = Path(p).suffix.lower()
        for name, adapter in LANGUAGE_ADAPTERS.items():
            if ext in adapter.extensions:
                found.add(name)
    return sorted(found)


class GitForgeAdapter(Protocol):
    """Provider abstraction preventing GitHub-specific assumptions from leaking into core."""

    forge_name: str

    def get_pull_request(self, repo_full_name: str, pr_number: int) -> dict[str, Any]: ...

    def get_user_permission(self, repo_full_name: str, username: str) -> str: ...


SUPPORTED_FORGES: dict[str, dict[str, Any]] = {
    "github": {"status": "supported", "liveVerified": True, "auth": "GitHub App"},
    "gitlab": {"status": "adapter_interface_only", "liveVerified": False, "auth": "not_configured"},
    "bitbucket": {
        "status": "adapter_interface_only",
        "liveVerified": False,
        "auth": "not_configured",
    },
}


@dataclass(frozen=True)
class SandboxResult:
    language: str
    command: str
    status: str  # passed | failed | timeout | error | cancelled
    exit_code: int | None
    duration_ms: int
    timed_out: bool
    output_excerpt: str


def build_sanitized_env() -> dict[str, str]:
    """Return minimal allowlisted env dict stripping all credentials and app secrets."""
    return {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}


def _safe_write_files(workspace: Path, files: dict[str, str]) -> list[Path]:
    written: list[Path] = []
    root = workspace.resolve()
    for rel_path, content in files.items():
        if not rel_path or rel_path.startswith(("/", "\\")) or "\x00" in rel_path:
            raise ValueError(f"Unsafe sandbox path rejected: {rel_path!r}")
        target = (root / rel_path).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Path traversal outside sandbox rejected: {rel_path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(target)
    return written


class SandboxRunner:
    """Executes allowlisted verification commands inside an isolated temporary workspace."""

    def run(
        self,
        *,
        language: str,
        check_name: str,
        files: dict[str, str],
        timeout_seconds: int = 30,
        cancel_event: threading.Event | None = None,
        execution_enabled: bool = False,
    ) -> SandboxResult:
        norm_lang = language.lower().strip()
        norm_check = check_name.lower().strip()
        adapter = LANGUAGE_ADAPTERS.get(norm_lang)
        if adapter is None:
            return SandboxResult(
                language=language,
                command=check_name,
                status="error",
                exit_code=None,
                duration_ms=0,
                timed_out=False,
                output_excerpt=f"Unsupported language adapter: {language}",
            )
        base_argv = adapter.verify_commands.get(norm_check)
        if base_argv is None:
            return SandboxResult(
                language=language,
                command=check_name,
                status="error",
                exit_code=None,
                duration_ms=0,
                timed_out=False,
                output_excerpt=f"Disallowed check '{check_name}' for language '{language}'",
            )
        is_syntax_only = norm_lang == "python" and norm_check == "syntax"
        if not is_syntax_only and not execution_enabled:
            return SandboxResult(
                language=language,
                command=" ".join(base_argv),
                status="error",
                exit_code=None,
                duration_ms=0,
                timed_out=False,
                output_excerpt=(
                    "Arbitrary code execution is disabled (SANDBOX_EXECUTION_ENABLED=false); "
                    "only Python syntax checks are permitted."
                ),
            )
        if cancel_event is not None and cancel_event.is_set():
            return SandboxResult(
                language=language,
                command=check_name,
                status="cancelled",
                exit_code=None,
                duration_ms=0,
                timed_out=False,
                output_excerpt="Execution cancelled before start.",
            )

        start = time.monotonic()
        bounded_timeout = max(1, min(120, int(timeout_seconds)))
        with tempfile.TemporaryDirectory(prefix="rp-sandbox-") as tmp:
            workspace = Path(tmp)
            try:
                written = _safe_write_files(workspace, files)
            except ValueError as exc:
                return SandboxResult(
                    language=language,
                    command=check_name,
                    status="error",
                    exit_code=None,
                    duration_ms=int((time.monotonic() - start) * 1000),
                    timed_out=False,
                    output_excerpt=str(exc),
                )
            argv = list(base_argv)
            if language == "python" and check_name == "syntax":
                py_files = [str(p) for p in written if p.suffix == ".py"]
                if not py_files:
                    return SandboxResult(
                        language=language,
                        command=check_name,
                        status="passed",
                        exit_code=0,
                        duration_ms=int((time.monotonic() - start) * 1000),
                        timed_out=False,
                        output_excerpt="No Python files to syntax-check.",
                    )
                argv.extend(py_files)
            try:
                proc = subprocess.run(  # noqa: S603 - explicit allowlisted argv, shell=False
                    argv,
                    cwd=str(workspace),
                    env=build_sanitized_env(),
                    capture_output=True,
                    text=True,
                    timeout=bounded_timeout,
                    shell=False,
                )
                combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                status = "passed" if proc.returncode == 0 else "failed"
                return SandboxResult(
                    language=language,
                    command=" ".join(base_argv),
                    status=status,
                    exit_code=proc.returncode,
                    duration_ms=int((time.monotonic() - start) * 1000),
                    timed_out=False,
                    output_excerpt=combined[:_MAX_OUTPUT_CHARS],
                )
            except subprocess.TimeoutExpired as exc:
                out = str(exc.stdout or "")[:_MAX_OUTPUT_CHARS]
                return SandboxResult(
                    language=language,
                    command=" ".join(base_argv),
                    status="timeout",
                    exit_code=None,
                    duration_ms=int((time.monotonic() - start) * 1000),
                    timed_out=True,
                    output_excerpt=out or f"Timed out after {bounded_timeout}s",
                )
            except FileNotFoundError:
                return SandboxResult(
                    language=language,
                    command=" ".join(base_argv),
                    status="error",
                    exit_code=None,
                    duration_ms=int((time.monotonic() - start) * 1000),
                    timed_out=False,
                    output_excerpt=(
                        f"Runtime binary '{base_argv[0]}' not installed in sandbox host."
                    ),
                )
