"""Documentation Intelligence & Drift Detection (F18).

Grounds every finding in real AST-inspected source files with exact line numbers.
Never fabricates APIs or silently overwrites existing documentation.
"""

from __future__ import annotations

import ast
from typing import Any


def scan_python_doc_gaps(rel_path: str, content: str) -> dict[str, Any]:
    """Identify undocumented public classes/functions and module docstrings in Python source."""
    norm = rel_path.replace("\\", "/")
    try:
        tree = ast.parse(content, filename=norm)
    except SyntaxError:
        return {"path": norm, "parseError": True, "totalPublic": 0, "documented": 0, "missing": []}

    missing: list[dict[str, Any]] = []
    total_public = 0
    documented = 0

    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            total_public += 1
            if ast.get_docstring(node):
                documented += 1
            else:
                kind = "class" if isinstance(node, ast.ClassDef) else "function"
                missing.append(
                    {
                        "path": norm,
                        "line": node.lineno,
                        "symbol": node.name,
                        "kind": kind,
                        "suggestion": (
                            f"Add a concise docstring describing `{node.name}` "
                            f"at {norm}:{node.lineno}."
                        ),
                    }
                )
    return {
        "path": norm,
        "parseError": False,
        "hasModuleDocstring": bool(ast.get_docstring(tree)),
        "totalPublic": total_public,
        "documented": documented,
        "missing": missing,
    }


def analyze_docs(files: dict[str, str]) -> dict[str, Any]:
    """Aggregate source-grounded documentation findings across a set of files."""
    total_public = 0
    documented = 0
    findings: list[dict[str, Any]] = []
    for path, content in sorted(files.items()):
        if not path.endswith(".py"):
            continue
        res = scan_python_doc_gaps(path, content)
        total_public += int(res["totalPublic"])
        documented += int(res["documented"])
        findings.extend(res["missing"])
    ratio = round(documented / total_public, 3) if total_public > 0 else None
    return {
        "filesScanned": sum(1 for p in files if p.endswith(".py")),
        "totalPublicSymbols": total_public,
        "documentedSymbols": documented,
        "documentationCoverageRatio": ratio,
        "formula": "documentedSymbols / totalPublicSymbols (public top-level Python symbols)",
        "findings": findings[:200],
    }
