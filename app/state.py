"""Typed task state + breakpoint resume (Phase 3).

The state file is logs/state_<run_id>.json; the schema lives here
now (RunState moved from the deleted app/guard.py in the 2026-11-30
Learn pivot — the file held the old enforcement layer: step budget,
failure lock, tool whitelist, citation validation. All of that is
gone. What remains is plain state: run_id/task/status/steps, the
Phase 3 plan fields, and load/save helpers. Nothing here blocks,
locks, or rejects a run: status is informational only.

Conventions (from the resumable-contracts skill):
- plan steps are stable once written: plan never renumbers
  completed steps silently — re-planning keeps completed indices
  that still exist and drops the rest.
- a step is done only when checkpoint says so, with evidence:
  a note and, when there is one, an artifact path on disk.
- resume output is the authoritative current position + the exact
  next action, compact enough to paste into a fresh conversation.
  It never contains secrets: notes are stored verbatim, so do not
  put credentials in a checkpoint note.
"""
from __future__ import annotations

import json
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
    # --- Phase 3 typed task state (all optional, so Phase 1/2 state
    # files without them still validate).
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
    state_path(state.run_id).write_text(
        state.model_dump_json(ensure_ascii=False), encoding="utf-8"
    )


# TaskState is RunState with the Phase 3 fields. It is a subclass
# (not a second model) so there is exactly one state schema.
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
    # Keep completed indices that still exist under the new plan.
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
