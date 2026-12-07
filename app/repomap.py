"""Dynamic Symbol-Level Repository Map with PageRank Citation Graph (v9 — inspired by Aider).

Zero external dependencies:
- Uses Python's `ast` for `.py` files and lightweight regex for `.ts/.tsx/.js/.jsx`
  to extract BOTH symbol definitions AND cross-file imports/identifier references.
- Builds a directed dependency/reference graph across files and runs pure-Python
  Personalized PageRank (d=0.85, optional `--focus` boost) so structurally central
  files rank at the top.
- Packs the highest-ranked files into a configurable `--max-chars` budget so Muse
  gets maximum codebase awareness without blowing up context.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

_SKIP_DIRS = {
    ".venv", "venv", "__pycache__", ".pytest_cache", ".git",
    "node_modules", "dist", "build", ".next", "logs", "coverage",
}

_TS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:function|class|interface|type|const)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_TS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+.*?\s+from\s+['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\)"""
)
_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")


def _py_parse(path: Path) -> tuple[list[str], set[str], set[str]]:
    """Return (display_symbols, defined_names, referenced_module_or_ident_names)."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [], set(), set()

    syms: list[str] = []
    defined: set[str] = set()
    refs: set[str] = set()

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            defined.add(node.name)
            methods = [
                n.name for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not n.name.startswith("_")
            ][:6]
            suffix = f"({', '.join(methods)})" if methods else ""
            syms.append(f"class {node.name}{suffix}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                defined.add(node.name)
                syms.append(f"def {node.name}()")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                refs.add(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                refs.add(node.module.split(".")[-1])
            for alias in node.names:
                if alias.name != "*":
                    refs.add(alias.name)
        elif isinstance(node, ast.Name):
            if len(node.id) >= 3:
                refs.add(node.id)
        elif isinstance(node, ast.Attribute):
            if len(node.attr) >= 3:
                refs.add(node.attr)

    return syms[:15], defined, refs


def _ts_parse(path: Path) -> tuple[list[str], set[str], set[str]]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    seen: list[str] = []
    defined: set[str] = set()
    for m in _TS_SYMBOL_RE.finditer(text):
        name = m.group(1)
        if name not in seen and len(name) > 1:
            seen.append(name)
            defined.add(name)
        if len(seen) >= 15:
            break

    refs: set[str] = set()
    for m in _TS_IMPORT_RE.finditer(text):
        spec = m.group(1) or m.group(2) or ""
        if spec:
            leaf = spec.rstrip("/").split("/")[-1]
            refs.add(re.sub(r"\.(?:ts|tsx|js|jsx|mjs)$", "", leaf))
    for ident in _IDENT_RE.findall(text):
        if ident not in defined:
            refs.add(ident)
    return seen, defined, refs


def _pagerank(
    nodes: list[str],
    edges: dict[str, dict[str, float]],
    focus: set[str],
    damping: float = 0.85,
    iterations: int = 20,
) -> dict[str, float]:
    n = len(nodes)
    if n == 0:
        return {}
    # Personalization vector: focus files get 5x weight
    raw_p = {u: (5.0 if u in focus else 1.0) for u in nodes}
    p_sum = sum(raw_p.values())
    personal = {u: raw_p[u] / p_sum for u in nodes}

    rank = dict(personal)
    out_sums = {u: sum(edges.get(u, {}).values()) for u in nodes}

    for _ in range(iterations):
        new_rank = {u: (1.0 - damping) * personal[u] for u in nodes}
        dangling = sum(rank[u] for u in nodes if out_sums[u] == 0.0)
        if dangling > 0.0:
            for u in nodes:
                new_rank[u] += damping * dangling * personal[u]
        for u in nodes:
            denom = out_sums[u]
            if denom <= 0.0:
                continue
            share = damping * rank[u] / denom
            for v, w in edges[u].items():
                if v in new_rank:
                    new_rank[v] += share * w
        rank = new_rank
    return rank


def build_repomap(
    target_dir: str,
    *,
    max_files: int = 80,
    focus_files: list[str] | None = None,
    max_chars: int = 8000,
) -> dict:
    """Scan a project tree, compute PageRank over symbol citations, and pack into budget."""
    root = Path(target_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"directory not found: {root}")

    raw_entries: list[dict] = []
    definer_index: dict[str, list[str]] = {}
    stem_index: dict[str, list[str]] = {}

    for path in sorted(root.rglob("*")):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext not in (".py", ".ts", ".tsx", ".js", ".jsx"):
            continue
        rel = str(path.relative_to(root))
        try:
            line_count = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        except OSError:
            line_count = 0
        syms, defined, refs = _py_parse(path) if ext == ".py" else _ts_parse(path)
        raw_entries.append({
            "path": rel,
            "lines": line_count,
            "symbols": syms,
            "_defined": defined,
            "_refs": refs,
        })
        for name in defined:
            definer_index.setdefault(name, []).append(rel)
        if path.stem not in ("__init__", "index"):
            stem_index.setdefault(path.stem, []).append(rel)
        if len(raw_entries) >= max_files:
            break

    # Build directed citation graph: file A -> file B if A imports B's stem or uses B's defined symbols
    nodes = [e["path"] for e in raw_entries]
    edges: dict[str, dict[str, float]] = {u: {} for u in nodes}
    inbound_counts: dict[str, int] = {u: 0 for u in nodes}

    for e in raw_entries:
        src = e["path"]
        refs: set[str] = e["_refs"]
        targets_seen: set[str] = set()
        for r in refs:
            for dst in stem_index.get(r, ()):
                if dst != src:
                    edges[src][dst] = edges[src].get(dst, 0.0) + 2.0
                    targets_seen.add(dst)
            for dst in definer_index.get(r, ()):
                if dst != src:
                    edges[src][dst] = edges[src].get(dst, 0.0) + 1.0
                    targets_seen.add(dst)
        for dst in targets_seen:
            inbound_counts[dst] += 1

    focus_set: set[str] = set()
    for f in focus_files or []:
        norm = f.strip().lstrip("./")
        for n in nodes:
            if n == norm or n.endswith("/" + norm) or Path(n).name == norm:
                focus_set.add(n)

    ranks = _pagerank(nodes, edges, focus_set)

    entries: list[dict] = []
    for e in raw_entries:
        p = e["path"]
        entries.append({
            "path": p,
            "lines": e["lines"],
            "symbols": e["symbols"],
            "rank": round(ranks.get(p, 0.0), 5),
            "inbound_refs": inbound_counts.get(p, 0),
            "focused": p in focus_set,
        })

    # Sort by PageRank descending, then path
    entries.sort(key=lambda x: (-x["rank"], x["path"]))

    header = f"# Dynamic Repo Map (PageRank) — {root.name} ({len(entries)} code files)"
    lines = [header]
    used_chars = len(header)
    included_count = 0
    truncated = False

    for e in entries:
        sym_str = ", ".join(e["symbols"]) if e["symbols"] else "(module)"
        ref_tag = f", refs={e['inbound_refs']}" if e["inbound_refs"] else ""
        focus_tag = " [FOCUS]" if e["focused"] else ""
        line = f"- `{e['path']}` ({e['lines']}L{ref_tag}{focus_tag}): {sym_str}"
        if max_chars > 0 and used_chars + len(line) + 1 > max_chars and included_count > 0:
            truncated = True
            break
        lines.append(line)
        used_chars += len(line) + 1
        included_count += 1

    if truncated:
        lines.append(f"... ({len(entries) - included_count} lower-ranked files omitted to fit {max_chars}-char budget)")

    return {
        "root": str(root),
        "file_count": len(entries),
        "included_count": included_count,
        "truncated": truncated,
        "focus_files": sorted(focus_set),
        "entries": entries,
        "map_text": "\n".join(lines),
    }
