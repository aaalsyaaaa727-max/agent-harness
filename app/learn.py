"""One-command Learn-layer starter pack (strategy §3 Layer 1, §8).

`learn context --query "<当前任务>"` assembles, in one call:
  - repository map (docs/repository-map.md, <30 lines by design);
  - current task progress (the named run, or the most recent run);
  - exact facts (structured_facts);
  - relevant unexpired semantic memories;
  - lessons whose domain/mistake/rule match the query;
  - matching skill summaries (name + trigger only — never a
    SKILL.md body, so the context cannot blow up).

Memory items (facts + lessons + semantic) share one `limit` cap,
facts first. The map, progress, and skill summaries are structural
and are not counted against the cap.
"""
from __future__ import annotations

from pathlib import Path

from . import memory as memory_mod
from . import skills as skills_mod
from . import state as task_state

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO_MAP_PATH = PROJECT_ROOT / "docs" / "repository-map.md"
LOGS_DIR = PROJECT_ROOT / "logs"


def _latest_run_id() -> str | None:
    files = sorted(task_state.logs_dir().glob("state_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    return files[-1].name[len("state_"):-len(".json")]


def build_learn_context(
    query: str | None = None,
    run_id: str | None = None,
    limit: int = 5,
    scope: str | None = None,
) -> dict:
    if limit < 1:
        raise memory_mod.MemoryError("invalid_context", "limit must be >= 1")
    repo_map = (
        REPO_MAP_PATH.read_text(encoding="utf-8").strip()
        if REPO_MAP_PATH.is_file()
        else ""
    )
    progress: dict | None = None
    effective_run = run_id or _latest_run_id()
    effective_scope = scope
    if effective_run:
        state = task_state.load_task_state(effective_run)
        progress = task_state.resume_context(state)
        if effective_scope is None and state.project_scope and state.project_scope != "global":
            effective_scope = state.project_scope
    memory = memory_mod.build_context(query=query, limit=limit, scope=effective_scope)
    skills = skills_mod.match_skills(query)

    lines = ["# Learn context (agent-phase1 starter pack)"]
    if query:
        lines.append(f"Query: {query}")
    if repo_map:
        lines.append("## Repository map")
        lines.append(repo_map)
    if progress:
        lines.append("## Current task progress")
        lines.append(progress["context_text"])
    lines.append(memory["context_text"])
    if skills:
        lines.append("## Matching skills (summaries only — load with `skill load <name>`)")
        for s in skills:
            lines.append(f"- {s['name']}: {s['trigger']}")
    return {
        "query": query,
        "limit": limit,
        "run_id": effective_run,
        "repository_map": repo_map,
        "progress": progress,
        "facts": memory["facts"],
        "lessons": memory["lessons"],
        "semantic_memories": memory["semantic_memories"],
        "skills": skills,
        "items": memory["items"],
        "total_memory_items": memory["total"],
        "context_text": "\n".join(lines),
    }
