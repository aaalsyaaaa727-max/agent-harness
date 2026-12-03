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


def state_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise StateError("invalid_run_id", "invalid run_id")
    return LOGS_DIR / f"state_{run_id}.json"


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
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    target = state_path(state.run_id)
    payload = state.model_dump_json(ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(LOGS_DIR), prefix=f".state_{state.run_id}_", suffix=".tmp"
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
        f"Run: {state.run_id} (status: {state.status})",
        f"Progress: {len(completed)}/{len(state.plan_steps)} steps done.",
    ]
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
