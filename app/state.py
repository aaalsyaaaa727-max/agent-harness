"""Typed task state + breakpoint resume (Phase 3, upgraded v2).

v2 upgrades:
- Atomic state persistence via temp file + `os.replace()` to prevent
  corrupt JSON under concurrent runs or interrupted writes.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"


def logs_dir() -> Path:
    raw = os.environ.get("AGENT_LOGS_DIR", "").strip()
    if raw:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else PROJECT_ROOT / p
    return LOGS_DIR


class StateError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RunState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    task: str = Field(min_length=1, max_length=500)
    status: Literal["active", "completed", "blocked"] = "active"
    steps: int = Field(default=0, ge=0)
    consecutive_failures: int = Field(default=0, ge=0)
    stop_reason: str | None = None
    # --- Phase 3 typed task state (all optional, backward compatible)
    goal: str = Field(default="", max_length=500)
    plan_steps: list[str] = Field(default_factory=list)
    completed_steps: list[int] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    # --- v9.1 Direction Lock & Project Scope Isolation (backward compatible)
    project_scope: str = Field(default="global", max_length=120)
    locked_direction: str = Field(default="", max_length=1000)
    contract_required: bool = False


def state_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise StateError("invalid_run_id", "invalid run_id")
    return logs_dir() / f"state_{run_id}.json"


def load_state(run_id: str) -> RunState:
    path = state_path(run_id)
    if not path.is_file():
        raise StateError("run_not_found", f"run not found: {run_id}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return RunState.model_validate(data)
    except Exception as exc:  # corrupt state file -> refuse, do not guess
        raise StateError("corrupt_state", f"corrupt state file: {exc}") from exc


def save_state(state: RunState) -> None:
    logs_dir().mkdir(parents=True, exist_ok=True)
    target = state_path(state.run_id)
    payload = state.model_dump_json(ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(logs_dir()), prefix=f".state_{state.run_id}_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class TaskState(RunState):
    pass


def load_task_state(run_id: str) -> TaskState:
    state = load_state(run_id)
    return TaskState.model_validate(state.model_dump())


def apply_plan(state: TaskState, steps: list[str], goal: str | None = None) -> TaskState:
    if not steps or not isinstance(steps, list):
        raise StateError("invalid_plan", "plan needs a non-empty list of step strings")
    clean: list[str] = []
    for step in steps:
        if not isinstance(step, str) or not step.strip():
            raise StateError("invalid_plan", "every plan step must be a non-empty string")
        clean.append(step.strip()[:500])
    if goal is not None:
        if not isinstance(goal, str) or not goal.strip():
            raise StateError("invalid_plan", "goal must be a non-empty string")
        state.goal = goal.strip()[:500]
    state.completed_steps = sorted({i for i in state.completed_steps if 0 <= i < len(clean)})
    state.plan_steps = clean
    save_state(state)
    return state


def _derive_scope_from_dir(project_dir: str | Path) -> str:
    import re as _re
    name = Path(project_dir).expanduser().resolve().name
    slug = _re.sub(r"[\s_]+", "-", name.strip().lower())
    slug = _re.sub(r"[^a-z0-9一-鿿\-]+", "-", slug).strip("-")
    return f"project:{slug}" if slug else "global"


def lock_direction(
    state: TaskState,
    direction: str,
    *,
    project_scope: str | None = None,
    project_dir: str | Path | None = None,
    force: bool = False,
) -> tuple[TaskState, str | None]:
    """Lock the agreed direction/style for this run (v9.1 Pivot Gate).

    - Auto-derives `project:<dirname>` when `project_dir` is provided without explicit `project_scope`.
    - Writes a visible `.muse-direction.md` contract inside `project_dir` so even direct-edit
      agents that bypass CLI immediately see the locked direction.
    - Rejects silent overwrites unless `force=True` (explicit user confirmation).
    """
    clean_dir = (direction or "").strip()
    if not clean_dir or len(clean_dir) > 1000:
        raise StateError("invalid_direction", "direction must be 1-1000 characters")
    if state.locked_direction and state.locked_direction != clean_dir and not force:
        raise StateError(
            "direction_locked",
            f"Direction is already locked to {state.locked_direction!r}. "
            "Ask the user to confirm before pivoting, then pass --force.",
        )
    if state.locked_direction and state.locked_direction != clean_dir and force:
        state.notes.append(
            f"direction pivoted (user-confirmed): {state.locked_direction[:120]} -> {clean_dir[:120]}"
        )
    state.locked_direction = clean_dir

    if project_scope is not None and project_scope.strip():
        from . import memory as _mem
        state.project_scope = _mem._norm_scope(project_scope)
    elif project_dir is not None and state.project_scope == "global":
        state.project_scope = _derive_scope_from_dir(project_dir)

    save_state(state)

    lock_file_str: str | None = None
    if project_dir is not None:
        pdir = Path(project_dir).expanduser().resolve()
        pdir.mkdir(parents=True, exist_ok=True)
        lf = pdir / ".muse-direction.md"
        lf.write_text(
            f"# Project Direction Lock (v9.1)\n\n"
            f"- **Run ID**: `{state.run_id}`\n"
            f"- **Project Scope**: `{state.project_scope}`\n"
            f"- **Locked Direction**: {state.locked_direction}\n"
            f"- **Pivot Rule**: 优化当前方向内细节可放手直接做；推翻体裁、删除核心元素或换风格前必须先向用户一句确认（再带 `--force` 更新本锁）。\n"
            f"- **Precedence**: 本文件与当前对话指令优先级高于 `~/MEMORY.md` 中的任何跨项目历史记录。\n",
            encoding="utf-8",
        )
        lock_file_str = str(lf)
    return state, lock_file_str


def apply_checkpoint(
    state: TaskState,
    idx: int,
    note: str = "",
    artifact: str | None = None,
) -> TaskState:
    if not state.plan_steps:
        raise StateError("no_plan", "no plan yet for this run: run `plan` first")
    if not isinstance(idx, int) or not 0 <= idx < len(state.plan_steps):
        raise StateError(
            "invalid_step",
            f"step index out of range: {idx} (plan has {len(state.plan_steps)} steps, 0-based)",
        )
    if idx not in state.completed_steps:
        state.completed_steps = sorted([*state.completed_steps, idx])
    if note:
        state.notes.append(f"step {idx}: {note[:500]}")
    if artifact:
        state.artifacts[str(idx)] = artifact[:1000]
    save_state(state)
    return state


def remaining_steps(state: TaskState) -> list[dict]:
    done = set(state.completed_steps)
    return [
        {"index": i, "step": step}
        for i, step in enumerate(state.plan_steps)
        if i not in done
    ]


def completed_steps_detail(state: TaskState) -> list[dict]:
    return [
        {
            "index": i,
            "step": state.plan_steps[i],
            "artifact": state.artifacts.get(str(i)),
        }
        for i in sorted(state.completed_steps)
        if 0 <= i < len(state.plan_steps)
    ]


def resume_context(state: TaskState) -> dict:
    remaining = remaining_steps(state)
    completed = completed_steps_detail(state)
    goal = state.goal or state.task
    next_action = (
        f"Do step {remaining[0]['index']}: {remaining[0]['step']}"
        if remaining
        else "All planned steps are done. Run submit to finish, or plan new steps."
    )
    lines = [
        f"Goal: {goal}",
        f"Run: {state.run_id} (status: {state.status}, scope: {state.project_scope})",
        f"Progress: {len(completed)}/{len(state.plan_steps)} steps done.",
    ]
    if state.locked_direction:
        lines.append(
            f"Locked direction (DO NOT pivot without explicit user confirmation): {state.locked_direction}"
        )
    if completed:
        lines.append("Done:")
        for item in completed:
            suffix = f" -> {item['artifact']}" if item.get("artifact") else ""
            lines.append(f"  [{item['index']}] {item['step']}{suffix}")
    if remaining:
        lines.append("Remaining:")
        for item in remaining:
            lines.append(f"  [{item['index']}] {item['step']}")
    if state.notes:
        lines.append("Notes:")
        for note in state.notes[-10:]:
            lines.append(f"  - {note}")
    lines.append(f"Next action: {next_action}")
    return {
        "run_id": state.run_id,
        "goal": goal,
        "task": state.task,
        "status": state.status,
        "steps_used": state.steps,
        "plan_steps": list(state.plan_steps),
        "completed_steps": sorted(state.completed_steps),
        "completed": completed,
        "remaining_steps": remaining,
        "artifacts": dict(state.artifacts),
        "notes": list(state.notes),
        "next_action": next_action,
        "context_text": "\n".join(lines),
    }
