"""OS-Isolated Sandbox Runner (F12) & Multi-Language / Forge Adapters (F21).

Security model:
- Non-syntax execution is disabled by default (`SANDBOX_EXECUTION_ENABLED=false`).
- Only Python `syntax` (`py_compile`) runs without OS-level isolation.
- When `execution_enabled=True` for non-syntax checks, the runner **requires** a verified
  OS-level isolation backend (`bwrap` on Linux or `sandbox-exec` Seatbelt on macOS) and
  **fails closed** if unavailable (e.g., Windows without AppContainer helper or Linux
  without Bubblewrap). It **never** silently falls back to unsandboxed subprocess execution.
- Rejects symlinks, path traversal, null bytes, disallowed executables, and inherits only
  an explicit minimal environment allowlist.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess  # noqa: S404 - explicit argv allowlist only, never shell=True
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

_SAFE_ENV_KEYS = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"})
_MAX_OUTPUT_CHARS = 4096
_DEFAULT_MEMORY_LIMIT_BYTES = 512 * 1024 * 1024  # 512 MiB
_DEFAULT_FILE_SIZE_LIMIT_BYTES = 20 * 1024 * 1024  # 20 MiB
_DEFAULT_OPEN_FILES_LIMIT = 256
_DEFAULT_NPROC_LIMIT = 64  # Per-UID defense-in-depth (not container PID isolation)
_DEFAULT_CPU_MAX = "50000 100000"  # 50% of one CPU core per 100ms period
_DEFAULT_PIDS_MAX = 64
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_SAFE_CGROUP_NAME_RE = re.compile(r"^rp-sbx-[a-z0-9\-]{8,48}$")
_FORBIDDEN_MOUNT_PREFIXES = frozenset({"/", "/home", "/root", "/etc", "/var", "/proc", "/sys"})


class CgroupV2Scope:
    """Manages a unique delegated cgroup v2 scope for aggregate process-tree limits.

    Lifecycle:
    1. Validate unique name against `_SAFE_CGROUP_NAME_RE`.
    2. Create `<cgroup_root>/<name>`.
    3. Write and read-back verify `memory.max`, `pids.max`, and `cpu.max`.
    4. Attach executing PID via `cgroup.procs` and verify membership.
    5. Terminate all processes (`cgroup.kill` / `SIGKILL`), wait briefly, and `rmdir`.
    """

    def __init__(
        self,
        name: str | None = None,
        *,
        cgroup_root: Path = _CGROUP_ROOT,
        memory_max_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
        pids_max: int = _DEFAULT_PIDS_MAX,
        cpu_max: str = _DEFAULT_CPU_MAX,
    ) -> None:
        self.name = name or f"rp-sbx-{uuid.uuid4().hex[:16]}"
        if not _SAFE_CGROUP_NAME_RE.match(self.name):
            raise ValueError(f"Unsafe cgroup scope name rejected: {self.name!r}")
        self.root = cgroup_root.resolve()
        self.path = (self.root / self.name).resolve()
        if not self.path.is_relative_to(self.root) or self.path == self.root:
            raise ValueError(f"Cgroup path traversal rejected: {self.name!r}")
        self.memory_max_bytes = max(16 * 1024 * 1024, int(memory_max_bytes))
        self.pids_max = max(4, int(pids_max))
        self.cpu_max = cpu_max
        self._created = False

    def create_and_apply_limits(self) -> None:
        """Create cgroup directory, apply aggregate limits, and verify via read-back."""
        self.path.mkdir(parents=False, exist_ok=False)
        self._created = True
        try:
            targets = {
                "memory.max": str(self.memory_max_bytes),
                "pids.max": str(self.pids_max),
                "cpu.max": self.cpu_max,
            }
            for filename, value in targets.items():
                ctl = self.path / filename
                ctl.write_text(value + "\n", encoding="utf-8")
                observed = ctl.read_text(encoding="utf-8").strip()
                if filename == "cpu.max":
                    if observed.split()[:1] != value.split()[:1]:
                        raise RuntimeError(f"cgroup_limit_mismatch:{filename}:{observed}")
                elif observed != value:
                    raise RuntimeError(f"cgroup_limit_mismatch:{filename}:{observed}")
        except Exception:
            self.cleanup()
            raise

    def attach_and_verify(self, pid: int) -> bool:
        """Attach `pid` into `cgroup.procs` and confirm membership by read-back."""
        procs_file = self.path / "cgroup.procs"
        procs_file.write_text(f"{int(pid)}\n", encoding="utf-8")
        members = {line.strip() for line in procs_file.read_text(encoding="utf-8").splitlines()}
        return str(int(pid)) in members

    def cleanup(self) -> None:
        """Kill all remaining processes in the cgroup, wait briefly, and remove it."""
        if not self._created or not self.path.exists():
            return
        kill_file = self.path / "cgroup.kill"
        if kill_file.exists():
            try:
                kill_file.write_text("1\n", encoding="utf-8")
            except OSError:
                pass
        else:
            procs_file = self.path / "cgroup.procs"
            if procs_file.exists():
                try:
                    for line in procs_file.read_text(encoding="utf-8").splitlines():
                        if line.strip().isdigit():
                            try:
                                os.kill(
                                    int(line.strip()),
                                    getattr(signal, "SIGKILL", signal.SIGTERM),
                                )
                            except OSError:
                                pass
                except OSError:
                    pass
        deadline = time.monotonic() + 2.0
        procs_file = self.path / "cgroup.procs"
        while time.monotonic() < deadline and procs_file.exists():
            try:
                remaining = procs_file.read_text(encoding="utf-8").strip()
                if not remaining:
                    break
            except OSError:
                break
            time.sleep(0.05)
        try:
            self.path.rmdir()
        except OSError:
            pass
        self._created = False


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
    isolation_backend: str = "syntax_only"


def probe_cgroup_v2() -> dict[str, Any]:
    """Detect whether delegated cgroup v2 aggregate resource limits are usable."""
    if not sys.platform.startswith("linux"):
        return {"available": False, "reason": "not_linux"}
    controllers = Path("/sys/fs/cgroup/cgroup.controllers")
    if not controllers.exists():
        return {"available": False, "reason": "cgroup_v2_missing"}
    try:
        available_controllers = set(controllers.read_text(encoding="utf-8").split())
    except OSError:
        return {"available": False, "reason": "cgroup_v2_unreadable"}
    required = {"memory", "pids", "cpu"}
    missing = sorted(required - available_controllers)
    if missing:
        return {"available": False, "reason": f"cgroup_v2_missing_controllers:{','.join(missing)}"}
    writable = os.access("/sys/fs/cgroup", os.W_OK)
    if not writable:
        return {"available": False, "reason": "cgroup_v2_not_delegated"}
    return {"available": True, "reason": "ok"}


def probe_os_sandbox(*, require_aggregate_limits: bool = True) -> dict[str, Any]:
    """Detect whether genuine OS-level sandbox isolation is available on this host."""
    plat = sys.platform
    if plat.startswith("linux"):
        bwrap = shutil.which("bwrap")
        if not bwrap:
            return {
                "available": False,
                "backend": "none",
                "platform": plat,
                "binary": None,
                "cgroup_v2_available": False,
                "reason": "bubblewrap_not_installed",
            }
        cg = probe_cgroup_v2()
        if require_aggregate_limits and not cg["available"]:
            return {
                "available": False,
                "backend": "none",
                "platform": plat,
                "binary": bwrap,
                "cgroup_v2_available": False,
                "reason": str(cg["reason"]),
            }
        return {
            "available": True,
            "backend": "bubblewrap",
            "platform": plat,
            "binary": bwrap,
            "cgroup_v2_available": bool(cg["available"]),
            "reason": "ok",
        }
    if plat == "darwin":
        sbox = "/usr/bin/sandbox-exec"
        if Path(sbox).exists():
            return {
                "available": True,
                "backend": "seatbelt",
                "platform": plat,
                "binary": sbox,
                "deprecated": True,
                "reason": "ok_deprecated_seatbelt",
            }
        return {
            "available": False,
            "backend": "none",
            "platform": plat,
            "binary": None,
            "deprecated": True,
            "reason": "seatbelt_not_available",
        }
    if plat == "win32":
        return {
            "available": False,
            "backend": "none",
            "platform": plat,
            "binary": None,
            "reason": "windows_appcontainer_not_available",
        }
    return {
        "available": False,
        "backend": "none",
        "platform": plat,
        "binary": None,
        "reason": f"unsupported_platform:{plat}",
    }


def _safe_runtime_mounts(extra_prefixes: tuple[str, ...] = ()) -> list[str]:
    """Return validated read-only runtime mount prefixes (SB-M1)."""
    candidates = ["/usr", "/lib", "/lib64", "/bin", "/etc/alternatives", *extra_prefixes]
    exe_prefix = str(Path(sys.executable).resolve().parent.parent)
    if exe_prefix not in _FORBIDDEN_MOUNT_PREFIXES and exe_prefix not in candidates:
        candidates.append(exe_prefix)
    mounts: list[str] = []
    for raw in candidates:
        if not raw or "\x00" in raw or any(ord(c) < 32 for c in raw):
            continue
        p = Path(raw)
        if not p.is_absolute() or ".." in p.parts:
            continue
        norm = str(p)
        if norm in _FORBIDDEN_MOUNT_PREFIXES:
            continue
        if p.exists() and not p.is_symlink() and norm not in mounts:
            mounts.append(norm)
    return mounts


def _escape_sbpl_string(raw: str) -> str:
    """Validate and escape a path for interpolation into macOS SBPL profiles (SB-M2)."""
    if not raw or "\x00" in raw or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError(f"Invalid control character in sandbox path: {raw!r}")
    return raw.replace("\\", "\\\\").replace('"', '\\"')


def _build_bwrap_argv(
    bwrap_path: str,
    workspace: Path,
    inner_argv: list[str],
    *,
    extra_ro_mounts: tuple[str, ...] = (),
) -> list[str]:
    """Build restrictive Bubblewrap invocation isolating FS, PID, net, IPC, and env."""
    argv = [
        bwrap_path,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",  # noqa: S108 - isolated tmpfs inside bwrap namespace
        "--bind",
        str(workspace),
        "/work",
        "--chdir",
        "/work",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/local/bin:/usr/bin:/bin",
        "--setenv",
        "HOME",
        "/tmp",  # noqa: S108 - isolated tmpfs inside bwrap namespace
        "--setenv",
        "LANG",
        "C.UTF-8",
    ]
    for ro_dir in _safe_runtime_mounts(extra_ro_mounts):
        argv.extend(["--ro-bind", ro_dir, ro_dir])
    argv.append("--")
    argv.extend(inner_argv)
    return argv


def _build_seatbelt_argv(sbox_path: str, workspace: Path, inner_argv: list[str]) -> list[str]:
    """Build restrictive macOS Seatbelt deny-default profile denying network and host writes."""
    ws = _escape_sbpl_string(str(workspace.resolve()))
    rules = [
        "(version 1)",
        "(deny default)",
        "(deny network*)",
        "(allow process-exec)",
        "(allow process-fork)",
        "(allow signal (target self))",
        '(allow file-read* (subpath "/usr") (subpath "/System") (subpath "/Library") '
        f'(subpath "/bin") (subpath "/sbin") (subpath "/dev") (subpath "{ws}"))',
        f'(allow file-write* (subpath "{ws}") (literal "/dev/null"))',
    ]
    return [sbox_path, "-p", "".join(rules), "--", *inner_argv]


def _make_posix_preexec(timeout_seconds: int) -> Any:
    """Apply best-effort POSIX resource limits (memory, CPU, fsize, nofile, nproc) in child."""
    if sys.platform == "win32":
        return None
    try:
        import resource
    except ImportError:
        return None

    def _apply_limits() -> None:
        resource.setrlimit(
            resource.RLIMIT_CPU, (max(1, timeout_seconds), max(1, timeout_seconds) + 1)
        )
        resource.setrlimit(
            resource.RLIMIT_AS, (_DEFAULT_MEMORY_LIMIT_BYTES, _DEFAULT_MEMORY_LIMIT_BYTES)
        )
        resource.setrlimit(
            resource.RLIMIT_FSIZE, (_DEFAULT_FILE_SIZE_LIMIT_BYTES, _DEFAULT_FILE_SIZE_LIMIT_BYTES)
        )
        resource.setrlimit(
            resource.RLIMIT_NOFILE, (_DEFAULT_OPEN_FILES_LIMIT, _DEFAULT_OPEN_FILES_LIMIT)
        )
        if hasattr(resource, "RLIMIT_NPROC"):
            resource.setrlimit(resource.RLIMIT_NPROC, (_DEFAULT_NPROC_LIMIT, _DEFAULT_NPROC_LIMIT))

    return _apply_limits


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate the sandboxed process and any spawned child processes."""
    try:
        if sys.platform != "win32":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def build_sanitized_env() -> dict[str, str]:
    """Return minimal allowlisted env dict stripping all credentials and app secrets."""
    return {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}


def _safe_write_files(workspace: Path, files: dict[str, str]) -> list[Path]:
    written: list[Path] = []
    root = workspace.resolve()
    for rel_path, content in files.items():
        if not rel_path or rel_path.startswith(("/", "\\")) or "\x00" in rel_path:
            raise ValueError(f"Unsafe sandbox path rejected: {rel_path!r}")
        raw_target = root / rel_path
        # Reject symlinks anywhere along the path before resolving.
        cur = raw_target
        while cur != root and cur != cur.parent:
            if cur.is_symlink():
                raise ValueError(f"Symlink path rejected in sandbox: {rel_path!r}")
            cur = cur.parent
        target = raw_target.resolve()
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

        isolation_backend = "syntax_only"
        os_probe: dict[str, Any] = {}
        if not is_syntax_only:
            os_probe = probe_os_sandbox()
            if not os_probe.get("available"):
                return SandboxResult(
                    language=language,
                    command=" ".join(base_argv),
                    status="error",
                    exit_code=None,
                    duration_ms=0,
                    timed_out=False,
                    output_excerpt=(
                        f"OS-level sandbox unavailable on this host ({os_probe.get('reason')}); "
                        "execution refused fail-closed."
                    ),
                    isolation_backend="none",
                )
            isolation_backend = str(os_probe["backend"])

        if cancel_event is not None and cancel_event.is_set():
            return SandboxResult(
                language=language,
                command=check_name,
                status="cancelled",
                exit_code=None,
                duration_ms=0,
                timed_out=False,
                output_excerpt="Execution cancelled before start.",
                isolation_backend=isolation_backend,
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
                    isolation_backend=isolation_backend,
                )

            inner_argv = list(base_argv)
            if is_syntax_only:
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
                        isolation_backend=isolation_backend,
                    )
                inner_argv.extend(py_files)

            if isolation_backend == "bubblewrap":
                argv = _build_bwrap_argv(str(os_probe["binary"]), workspace, inner_argv)
            elif isolation_backend == "seatbelt":
                argv = _build_seatbelt_argv(str(os_probe["binary"]), workspace, inner_argv)
            else:
                argv = inner_argv

            cgroup_scope: CgroupV2Scope | None = None
            try:
                if isolation_backend == "bubblewrap" and os_probe.get("cgroup_v2_available"):
                    cgroup_scope = CgroupV2Scope()
                    cgroup_scope.create_and_apply_limits()
                popen_kwargs: dict[str, Any] = {
                    "cwd": str(workspace),
                    "env": build_sanitized_env(),
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "shell": False,
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True
                    preexec = _make_posix_preexec(bounded_timeout)
                    if preexec is not None:
                        popen_kwargs["preexec_fn"] = preexec
                proc = subprocess.Popen(argv, **popen_kwargs)  # noqa: S603 - allowlisted argv
                if cgroup_scope is not None and not cgroup_scope.attach_and_verify(proc.pid):
                    _kill_process_tree(proc)
                    proc.wait(timeout=5)
                    return SandboxResult(
                        language=language,
                        command=" ".join(base_argv),
                        status="error",
                        exit_code=None,
                        duration_ms=int((time.monotonic() - start) * 1000),
                        timed_out=False,
                        output_excerpt="Failed to verify cgroup v2 attachment; execution aborted.",
                        isolation_backend="none",
                    )
                try:
                    stdout, stderr = proc.communicate(timeout=bounded_timeout)
                except subprocess.TimeoutExpired:
                    _kill_process_tree(proc)
                    proc.wait(timeout=5)
                    return SandboxResult(
                        language=language,
                        command=" ".join(base_argv),
                        status="timeout",
                        exit_code=None,
                        duration_ms=int((time.monotonic() - start) * 1000),
                        timed_out=True,
                        output_excerpt=f"Timed out after {bounded_timeout}s",
                        isolation_backend=isolation_backend,
                    )
                combined = ((stdout or "") + "\n" + (stderr or "")).strip()
                status = "passed" if proc.returncode == 0 else "failed"
                return SandboxResult(
                    language=language,
                    command=" ".join(base_argv),
                    status=status,
                    exit_code=proc.returncode,
                    duration_ms=int((time.monotonic() - start) * 1000),
                    timed_out=False,
                    output_excerpt=combined[:_MAX_OUTPUT_CHARS],
                    isolation_backend=isolation_backend,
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
                    isolation_backend=isolation_backend,
                )
            finally:
                if cgroup_scope is not None:
                    cgroup_scope.cleanup()
