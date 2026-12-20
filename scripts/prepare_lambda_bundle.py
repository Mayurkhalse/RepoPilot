"""Build a minimal, deterministic Lambda source staging directory for AWS SAM.

Copies ONLY the shared runtime Python packages (`core/`, `agent/`, `plugins/`,
`functions/`) and `requirements.txt` into `.aws-sam/staging/`, guaranteeing that
`frontend/`, `docs/`, `tests/`, `infra/`, `scripts/`, `.git/`, caches, and audit
reports are never packaged into Lambda artifacts.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DEST = _REPO_ROOT / ".aws-sam" / "staging"
_RUNTIME_DIRS = ("core", "agent", "plugins", "functions")
_RUNTIME_FILES = ("requirements.txt",)
_IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".DS_Store",
    "Thumbs.db",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
)


def prepare_staging(dest: Path = _DEFAULT_DEST, root: Path = _REPO_ROOT) -> int:
    """Recreate `dest` with only runtime source directories and `requirements.txt`."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    for dirname in _RUNTIME_DIRS:
        src = root / dirname
        if not src.is_dir():
            raise FileNotFoundError(f"Required runtime directory not found: {src}")
        shutil.copytree(src, dest / dirname, ignore=_IGNORE)

    for filename in _RUNTIME_FILES:
        src_file = root / filename
        if not src_file.is_file():
            raise FileNotFoundError(f"Required runtime manifest not found: {src_file}")
        shutil.copy2(src_file, dest / filename)

    total_bytes = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
    return total_bytes


def main() -> int:
    total_bytes = prepare_staging()
    mb = total_bytes / (1024 * 1024)
    print(f"Prepared Lambda staging bundle at .aws-sam/staging/ ({mb:.2f} MB source)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
