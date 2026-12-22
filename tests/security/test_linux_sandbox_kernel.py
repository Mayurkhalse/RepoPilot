"""Real Linux kernel-enforced Bubblewrap + cgroup v2 sandbox security tests.

NOTE: These tests are NEVER mocked as proof of OS isolation. When executed on a host
without Linux Bubblewrap + delegated cgroup v2 (e.g., Windows dev machines), the kernel
tests are explicitly skipped and reported as unverified.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from core.intelligence.sandbox import CgroupV2Scope, SandboxRunner, probe_os_sandbox

_LINUX_PROBE = probe_os_sandbox(require_aggregate_limits=True)
_HAS_LINUX_SANDBOX = bool(
    _LINUX_PROBE.get("available") and _LINUX_PROBE.get("backend") == "bubblewrap"
)


def test_cgroup_scope_rejects_unsafe_names() -> None:
    for bad in ("../escape", "rp-sbx-bad/sub", "arbitrary", "rp-sbx-short"):
        with pytest.raises(ValueError, match="Unsafe cgroup scope name"):
            CgroupV2Scope(bad)


def test_cgroup_scope_lifecycle_with_temp_hierarchy(tmp_path: Path) -> None:
    """Unit test of CgroupV2Scope limit read-back, attach check, and cleanup mechanics."""
    scope = CgroupV2Scope(
        name="rp-sbx-unittest01",
        cgroup_root=tmp_path,
        memory_max_bytes=64 * 1024 * 1024,
        pids_max=16,
        cpu_max="50000 100000",
    )
    scope.create_and_apply_limits()
    assert scope.path.exists()
    assert (scope.path / "memory.max").read_text(encoding="utf-8").strip() == str(64 * 1024 * 1024)
    assert (scope.path / "pids.max").read_text(encoding="utf-8").strip() == "16"
    assert (scope.path / "cpu.max").read_text(encoding="utf-8").strip() == "50000 100000"
    (scope.path / "cgroup.procs").write_text("", encoding="utf-8")
    # Regular filesystems cannot rmdir() a non-empty dir (only Linux cgroupfs can).
    for f in scope.path.iterdir():
        f.unlink()
    scope.cleanup()
    assert not scope.path.exists()


@pytest.mark.skipif(
    not _HAS_LINUX_SANDBOX,
    reason=f"Requires Linux Bubblewrap + delegated cgroup v2 ({_LINUX_PROBE.get('reason')})",
)
def test_linux_kernel_bwrap_blocks_secrets_network_and_host_files(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    secret_file = tmp_path / "host_secret.txt"
    secret_file.write_text("TOP_SECRET_VALUE", encoding="utf-8")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "NEVER_LEAK_ME")
    monkeypatch.setenv("DATABASE_URL", "postgresql://never-leak")

    code = (
        "import os, socket\n"
        "def test_isolated():\n"
        "    assert 'GITHUB_APP_PRIVATE_KEY' not in os.environ\n"
        "    assert 'DATABASE_URL' not in os.environ\n"
        f"    assert not os.path.exists({str(secret_file)!r})\n"
        "    try:\n"
        "        socket.create_connection(('1.1.1.1', 443), timeout=1)\n"
        "        raise AssertionError('network should be denied')\n"
        "    except OSError:\n"
        "        pass\n"
    )
    res = SandboxRunner().run(
        language="python",
        check_name="pytest",
        files={"test_isolation.py": code},
        timeout_seconds=15,
        execution_enabled=True,
    )
    assert res.isolation_backend == "bubblewrap"
    assert res.status == "passed", res.output_excerpt


@pytest.mark.skipif(
    not _HAS_LINUX_SANDBOX,
    reason=f"Requires Linux Bubblewrap + delegated cgroup v2 ({_LINUX_PROBE.get('reason')})",
)
def test_linux_kernel_timeout_cleans_up_cgroup_and_process_tree() -> None:
    before = (
        {p.name for p in Path("/sys/fs/cgroup").iterdir() if p.name.startswith("rp-sbx-")}
        if os.path.isdir("/sys/fs/cgroup")
        else set()
    )
    res = SandboxRunner().run(
        language="python",
        check_name="pytest",
        files={"test_hang.py": "import time\ndef test_hang():\n    time.sleep(30)\n"},
        timeout_seconds=2,
        execution_enabled=True,
    )
    assert res.status == "timeout"
    assert res.timed_out is True
    after = (
        {p.name for p in Path("/sys/fs/cgroup").iterdir() if p.name.startswith("rp-sbx-")}
        if os.path.isdir("/sys/fs/cgroup")
        else set()
    )
    assert after == before
