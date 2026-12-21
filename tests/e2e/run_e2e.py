"""Opt-in E2E test runner producing concise JSON output.

Usage:
  .\\.venv\\Scripts\\python.exe tests/e2e/run_e2e.py local
  .\\.venv\\Scripts\\python.exe tests/e2e/run_e2e.py security
  .\\.venv\\Scripts\\python.exe tests/e2e/run_e2e.py smoke
  .\\.venv\\Scripts\\python.exe tests/e2e/run_e2e.py all
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _mode_args(mode: str) -> list[str]:
    if mode == "local":
        return ["tests/e2e/", "-m", "not live and not aws", "-q"]
    if mode == "security":
        return ["tests/security/", "-q"]
    if mode == "smoke":
        return ["tests/e2e/test_production_smoke.py", "-m", "live", "-v"]
    if mode == "all":
        return ["-m", "not live and not aws", "-q"]
    raise SystemExit(f"Unknown mode '{mode}'. Choose from: local, security, smoke, all")


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    mode = args[0] if args else "local"
    cmd = [sys.executable, "-m", "pytest", *_mode_args(mode)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    summary = {
        "mode": mode,
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "tail": (proc.stdout or proc.stderr).strip().splitlines()[-5:],
    }
    print(json.dumps(summary, indent=2))
    out_path = Path("tests/e2e/.last_run.json")
    if mode == "smoke":
        # Keep smoke results visible without committing secrets
        out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
