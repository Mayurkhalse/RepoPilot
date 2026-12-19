"""Deterministic rule-based PR classifier (README §5.5).

Uses strictly file metadata and line counts from GitHub API — never PR text.
"""

from __future__ import annotations

import fnmatch
import posixpath

from core.config import Config
from core.models import Classification, FileChange, PRFacts, PRType, RiskLevel, SizeTier

_DEPENDENCY_FILES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "poetry.lock",
        "uv.lock",
        "pipfile",
        "pipfile.lock",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
    }
)


def normalise_repo_path(path: str) -> str:
    """Normalise a repository path to prevent traversal/dot-segment bypasses."""
    cleaned = path.replace("\\", "/").lstrip("/")
    normalised = posixpath.normpath(cleaned)
    if normalised.startswith("../") or normalised == "..":
        # Suspicious traversal path treated as security-sensitive downstream
        return normalised
    return normalised


def match_glob(path: str, pattern: str) -> bool:
    """Match a POSIX path against a glob supporting ** recursive segments."""
    norm_path = normalise_repo_path(path)
    norm_pat = pattern.replace("\\", "/").lstrip("/")
    if fnmatch.fnmatch(norm_path, norm_pat):
        return True
    if norm_pat.startswith("**/"):
        sub = norm_pat[3:]
        if fnmatch.fnmatch(norm_path, sub) or fnmatch.fnmatch(posixpath.basename(norm_path), sub):
            return True
    if norm_pat.endswith("/**"):
        prefix = norm_pat[:-3]
        if norm_path == prefix or norm_path.startswith(prefix + "/"):
            return True
    return False


def match_any_paths(files: list[FileChange], patterns: list[str]) -> list[str]:
    """Return sorted unique filenames matching any configured glob (including traversal)."""
    hits: set[str] = set()
    for f in files:
        norm = normalise_repo_path(f.filename)
        if norm.startswith("../") or norm == "..":
            hits.add(f.filename)
            continue
        for pat in patterns:
            if match_glob(norm, pat):
                hits.add(norm)
                break
        if f.previous_filename:
            prev_norm = normalise_repo_path(f.previous_filename)
            for pat in patterns:
                if match_glob(prev_norm, pat):
                    hits.add(prev_norm)
                    break
    return sorted(hits)


def _is_dependency_file(filename: str) -> bool:
    base = posixpath.basename(normalise_repo_path(filename)).lower()
    return base in _DEPENDENCY_FILES


class RuleBasedClassifier:
    """Deterministic PR classifier evaluated in strict safety order."""

    name = "rule_based"

    def classify(self, facts: PRFacts, config: Config) -> Classification:
        cls_cfg = config.pr_classification
        total_lines = facts.additions + facts.deletions
        file_count = len(facts.files)
        reasons: list[str] = []

        # Size tier
        small = cls_cfg.size.small
        medium = cls_cfg.size.medium
        if total_lines <= 10 and file_count <= 1:
            size_tier: SizeTier = "xs"
        elif total_lines <= small.max_lines and file_count <= small.max_files:
            size_tier = "small"
        elif total_lines <= medium.max_lines and file_count <= medium.max_files:
            size_tier = "medium"
        else:
            size_tier = "large"

        protected_hits = match_any_paths(
            facts.files,
            list(set(cls_cfg.security_paths + config.hard_floor.never_merge_paths)),
        )
        security_hits = match_any_paths(facts.files, cls_cfg.security_paths)
        public_api_hits = match_any_paths(facts.files, cls_cfg.public_api_globs)

        has_traversal = any(
            normalise_repo_path(f.filename).startswith("../")
            or normalise_repo_path(f.filename) == ".."
            for f in facts.files
        )

        # Type rules (first match wins)
        pr_type: PRType
        risk_level: RiskLevel
        if security_hits or has_traversal:
            pr_type = "security_sensitive"
            risk_level = "high"
            reasons.append(
                "security_traversal_path" if has_traversal else f"security_paths:{security_hits}"
            )
        elif public_api_hits and any(
            f.status in {"removed", "modified", "renamed"} for f in facts.files
        ):
            pr_type = "breaking"
            risk_level = "high"
            reasons.append(f"public_api_changed:{public_api_hits}")
        elif facts.files and all(_is_dependency_file(f.filename) for f in facts.files):
            pr_type = "dependency"
            risk_level = "medium"
            reasons.append("dependency_manifests_only")
        elif facts.files and all(
            any(match_glob(f.filename, g) for g in cls_cfg.docs_globs) for f in facts.files
        ):
            pr_type = "docs"
            risk_level = "low"
            reasons.append("docs_globs_only")
        elif size_tier in {"xs", "small"} and not any(f.status == "added" for f in facts.files):
            pr_type = "small_fix"
            risk_level = "low"
            reasons.append(f"small_size:{total_lines}_lines_{file_count}_files")
        elif size_tier == "medium" and not any(f.status == "added" for f in facts.files):
            pr_type = "medium"
            risk_level = "medium"
            reasons.append(f"medium_size:{total_lines}_lines_{file_count}_files")
        else:
            pr_type = "feature"
            risk_level = "medium" if size_tier != "large" else "high"
            reasons.append(f"feature_or_large:{total_lines}_lines_{file_count}_files")

        return Classification(
            type=pr_type,
            size_tier=size_tier,
            risk_level=risk_level,
            protected_paths_touched=protected_hits,
            reasons=reasons,
        )
