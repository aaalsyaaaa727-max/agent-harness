"""Read-Only Universal Memory Bridge (v10.5).

Automatically discovers and reads a user's existing host memory files
(~/MEMORY.md, ~/USER.md, ~/IDENTITY.md, ~/CLAUDE.md, or paths listed in
AGENT_EXTERNAL_MEMORY_FILES) in strict READ-ONLY mode so Agent Harness
adapts seamlessly to ANY user's existing memory without ever overwriting
or conflicting with their personal setup.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_CANDIDATE_NAMES = ("MEMORY.md", "USER.md", "IDENTITY.md", "CLAUDE.md")


def discover_external_memory_files(home_dir: Path | None = None) -> list[Path]:
    """Return existing readable external memory files in $HOME and env overrides."""
    found: list[Path] = []
    seen: set[str] = set()

    env_raw = os.environ.get("AGENT_EXTERNAL_MEMORY_FILES", "").strip()
    if env_raw:
        for part in env_raw.split(os.pathsep):
            p = Path(part.strip()).expanduser()
            if p.is_file():
                rp = str(p.resolve())
                if rp not in seen:
                    seen.add(rp)
                    found.append(p)

    home = Path(home_dir).expanduser() if home_dir else Path.home()
    for name in DEFAULT_CANDIDATE_NAMES:
        p = home / name
        if p.is_file():
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                found.append(p)
    return found


def read_external_memory_summary(
    *,
    home_dir: Path | None = None,
    max_chars_per_file: int = 1200,
    max_total_chars: int = 3200,
) -> dict:
    """Read compact, non-destructive excerpts of user's existing host memory files."""
    files = discover_external_memory_files(home_dir=home_dir)
    entries: list[dict] = []
    remaining = max_total_chars

    for fp in files:
        if remaining <= 0:
            break
        try:
            raw = fp.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if not raw:
            continue
        take = min(max_chars_per_file, remaining)
        excerpt = raw[:take]
        remaining -= len(excerpt)
        entries.append({
            "name": fp.name,
            "path": str(fp),
            "bytes": fp.stat().st_size,
            "truncated": len(raw) > len(excerpt),
            "excerpt": excerpt,
        })

    lines: list[str] = []
    if entries:
        lines.append("## Host external memory (read-only bridge — never overwritten)")
        for e in entries:
            lines.append(f"### {e['name']} ({e['bytes']} bytes)")
            lines.append(e["excerpt"])

    return {
        "count": len(entries),
        "files": entries,
        "bridge_text": "\n".join(lines),
    }
