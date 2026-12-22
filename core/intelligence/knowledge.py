"""Repository Knowledge Graph & Architecture Intelligence (F16, F17).

Builds real, evidence-backed graphs from source code AST / imports with incremental updates,
rename/delete cleanup, cycle detection, coupling hotspots, and change-impact analysis.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+[^'"]*from\s+|require\()\s*['"]([^'"]+)['"]""", re.MULTILINE
)
_GO_IMPORT_RE = re.compile(r"""^\s*"([^"]+)"\s*$""", re.MULTILINE)
_RUST_MOD_RE = re.compile(r"""^\s*(?:pub\s+)?(?:mod|use)\s+([a-zA-Z0-9_:]+)""", re.MULTILINE)


@dataclass(frozen=True)
class GraphNode:
    node_id: str
    kind: str  # file | class | function | endpoint
    path: str
    label: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphEdge:
    source_id: str
    target_id: str
    relation: str  # imports | defines | tests_for
    evidence: str


class RepoKnowledgeGraph:
    """In-memory repository-scoped knowledge graph supporting incremental updates."""

    def __init__(self, repo_id: str) -> None:
        self.repo_id = str(repo_id)
        self.nodes: dict[str, GraphNode] = {}
        self.edges: set[GraphEdge] = set()

    def remove_file(self, rel_path: str) -> None:
        norm = rel_path.replace("\\", "/")
        to_remove = {nid for nid, node in self.nodes.items() if node.path == norm}
        for nid in to_remove:
            self.nodes.pop(nid, None)
        self.edges = {
            e for e in self.edges if e.source_id not in to_remove and e.target_id not in to_remove
        }

    def rename_file(self, old_path: str, new_path: str, content: str) -> None:
        self.remove_file(old_path)
        self.index_file(new_path, content)

    def index_file(self, rel_path: str, content: str) -> None:
        norm = rel_path.replace("\\", "/")
        self.remove_file(norm)
        file_id = f"file:{norm}"
        is_test = "test" in norm.lower()
        self.nodes[file_id] = GraphNode(
            node_id=file_id,
            kind="file",
            path=norm,
            label=Path(norm).name,
            metadata={"is_test": is_test},
        )
        suffix = Path(norm).suffix.lower()
        if suffix == ".py":
            self._index_python(file_id, norm, content)
        elif suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs"}:
            for m in _JS_IMPORT_RE.finditer(content):
                target = f"module:{m.group(1)}"
                self.nodes.setdefault(
                    target, GraphNode(node_id=target, kind="module", path="", label=m.group(1))
                )
                self.edges.add(
                    GraphEdge(file_id, target, "imports", f"{norm}: import {m.group(1)}")
                )
        elif suffix == ".go":
            for m in _GO_IMPORT_RE.finditer(content):
                target = f"module:{m.group(1)}"
                self.nodes.setdefault(
                    target, GraphNode(node_id=target, kind="module", path="", label=m.group(1))
                )
                self.edges.add(GraphEdge(file_id, target, "imports", f"{norm}: {m.group(1)}"))
        elif suffix == ".rs":
            for m in _RUST_MOD_RE.finditer(content):
                target = f"module:{m.group(1)}"
                self.nodes.setdefault(
                    target, GraphNode(node_id=target, kind="module", path="", label=m.group(1))
                )
                self.edges.add(GraphEdge(file_id, target, "imports", f"{norm}: {m.group(1)}"))

    def _index_python(self, file_id: str, norm: str, content: str) -> None:
        try:
            tree = ast.parse(content, filename=norm)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = self._resolve_py_target(alias.name)
                    self.edges.add(
                        GraphEdge(
                            file_id,
                            target,
                            "imports",
                            f"{norm}:{node.lineno} import {alias.name}",
                        )
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                target = self._resolve_py_target(node.module)
                self.edges.add(
                    GraphEdge(
                        file_id,
                        target,
                        "imports",
                        f"{norm}:{node.lineno} from {node.module} import ...",
                    )
                )
            elif isinstance(node, ast.ClassDef):
                cid = f"class:{norm}:{node.name}"
                self.nodes[cid] = GraphNode(
                    node_id=cid,
                    kind="class",
                    path=norm,
                    label=node.name,
                    metadata={
                        "lineno": node.lineno,
                        "has_docstring": bool(ast.get_docstring(node)),
                    },
                )
                self.edges.add(GraphEdge(file_id, cid, "defines", f"{norm}:{node.lineno}"))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fid = f"func:{norm}:{node.name}"
                self.nodes[fid] = GraphNode(
                    node_id=fid,
                    kind="function",
                    path=norm,
                    label=node.name,
                    metadata={
                        "lineno": node.lineno,
                        "has_docstring": bool(ast.get_docstring(node)),
                    },
                )
                self.edges.add(GraphEdge(file_id, fid, "defines", f"{norm}:{node.lineno}"))

    def _resolve_py_target(self, module_name: str) -> str:
        candidate = f"file:{module_name.replace('.', '/')}.py"
        if candidate in self.nodes:
            return candidate
        mod_id = f"module:{module_name}"
        self.nodes.setdefault(
            mod_id, GraphNode(node_id=mod_id, kind="module", path="", label=module_name)
        )
        return mod_id

    def resolve_internal_edges(self) -> None:
        """Rewrite module:* edges to file:* edges when the target file exists in the graph."""
        mod_to_file: dict[str, str] = {}
        for nid, node in self.nodes.items():
            if node.kind == "file" and node.path.endswith(".py"):
                mod = node.path[:-3].replace("/", ".")
                mod_to_file[f"module:{mod}"] = nid
        updated: set[GraphEdge] = set()
        for e in self.edges:
            tgt = mod_to_file.get(e.target_id, e.target_id)
            updated.add(GraphEdge(e.source_id, tgt, e.relation, e.evidence))
        self.edges = updated

    def find_cycles(self, *, max_cycles: int = 20) -> list[list[str]]:
        """Detect circular import dependencies among file nodes using DFS."""
        adj: dict[str, list[str]] = defaultdict(list)
        for e in self.edges:
            if (
                e.relation == "imports"
                and e.source_id.startswith("file:")
                and e.target_id.startswith("file:")
            ):
                adj[e.source_id].append(e.target_id)
        cycles: list[list[str]] = []
        seen_sigs: set[tuple[str, ...]] = set()
        visited: set[str] = set()
        stack: list[str] = []
        on_stack: set[str] = set()

        def dfs(u: str) -> None:
            if len(cycles) >= max_cycles:
                return
            visited.add(u)
            stack.append(u)
            on_stack.add(u)
            for v in adj.get(u, ()):
                if v not in visited:
                    dfs(v)
                elif v in on_stack:
                    idx = stack.index(v)
                    cyc = stack[idx:] + [v]
                    sig = tuple(sorted(stack[idx:]))
                    if sig not in seen_sigs:
                        seen_sigs.add(sig)
                        cycles.append(cyc)
            stack.pop()
            on_stack.discard(u)

        for node_id in sorted(adj.keys()):
            if node_id not in visited:
                dfs(node_id)
        return cycles

    def change_impact(self, changed_files: list[str], *, max_depth: int = 3) -> list[str]:
        """Return files transitively importing any of `changed_files` (BFS blast radius)."""
        rev_adj: dict[str, set[str]] = defaultdict(set)
        for e in self.edges:
            if e.relation == "imports":
                rev_adj[e.target_id].add(e.source_id)
        seeds = {f"file:{p.replace(chr(92), '/')}" for p in changed_files}
        visited = set(seeds)
        q: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
        impacted: list[str] = []
        while q:
            cur, depth = q.popleft()
            if depth >= max_depth:
                continue
            for nxt in sorted(rev_adj.get(cur, ())):
                if nxt not in visited:
                    visited.add(nxt)
                    if nxt.startswith("file:"):
                        impacted.append(nxt.removeprefix("file:"))
                    q.append((nxt, depth + 1))
        return impacted

    def analyze_architecture(self, *, changed_files: list[str] | None = None) -> dict[str, Any]:
        self.resolve_internal_edges()
        file_nodes = [n for n in self.nodes.values() if n.kind == "file"]
        in_deg: dict[str, int] = defaultdict(int)
        out_deg: dict[str, int] = defaultdict(int)
        for e in self.edges:
            if e.relation == "imports":
                out_deg[e.source_id] += 1
                in_deg[e.target_id] += 1
        cycles = self.find_cycles()
        hotspots = sorted(
            (
                {
                    "path": n.path,
                    "inDegree": in_deg[n.node_id],
                    "outDegree": out_deg[n.node_id],
                    "totalCoupling": in_deg[n.node_id] + out_deg[n.node_id],
                }
                for n in file_nodes
                if in_deg[n.node_id] + out_deg[n.node_id] > 0
            ),
            key=lambda x: (-int(str(x["totalCoupling"])), str(x["path"])),
        )[:10]
        return {
            "repoId": self.repo_id,
            "nodeCount": len(self.nodes),
            "fileCount": len(file_nodes),
            "edgeCount": len(self.edges),
            "cycles": cycles,
            "hotspots": hotspots,
            "impactedByChange": self.change_impact(changed_files or []),
            "nodes": [
                {"id": n.node_id, "kind": n.kind, "path": n.path, "label": n.label}
                for n in sorted(self.nodes.values(), key=lambda x: x.node_id)[:200]
            ],
            "edges": [
                {
                    "source": e.source_id,
                    "target": e.target_id,
                    "relation": e.relation,
                    "evidence": e.evidence,
                }
                for e in sorted(self.edges, key=lambda x: (x.source_id, x.target_id, x.relation))[
                    :300
                ]
            ],
        }
