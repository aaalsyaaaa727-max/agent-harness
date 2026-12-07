"""Bio-Inspired Prefrontal Orchestrator Kernel (v8 — Deep Multi-Agent Edition).

v8 optimizations on top of v7:
- `orch_status(run_id)`: compact graph status dashboard (node states,
  superstep, stall_count, ready_nodes, merged_artifacts, worktrees).
- `retry_node(run_id, node_id)`: LangGraph `RetryPolicy`-style node retry
  with bounded `max_retries` (default 2), preserving prior failure notes.
- `join_orchestrator(run_id, repo_dir=..., merge=..., cleanup=..., verify_cmd=...)`:
  LangGraph `defer`-style fan-in barrier + real `git worktree` branch merge
  into main with automatic conflict detection & clean abort, optional build/
  test verification command, and worktree/branch cleanup!
- Upstream artifact & note propagation: `dispatch_ready` injects completed
  dependency outputs directly into each downstream specialist's private brief.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import logs_mgmt
from .trace import append_trace


class OrchestratorError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class TaskNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=300)
    depends_on: list[str] = Field(default_factory=list)
    owned_paths: list[str] = Field(default_factory=list)
    verify_cmd: str | None = None
    status: Literal["pending", "running", "done", "failed", "skipped"] = "pending"
    artifacts: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    worktree_path: str | None = None
    branch_name: str | None = None
    attempts: int = Field(default=0, ge=0)
    max_retries: int = Field(default=2, ge=0, le=5)
    agent_id: str | None = None


class TaskLedger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1, max_length=600)
    facts: list[str] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    shared_contracts: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)


class ProgressEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    superstep: int = Field(ge=0)
    timestamp: str
    is_complete: bool
    is_looping: bool
    making_progress: bool
    next_speaker: str
    instruction: str
    node_id: str | None = None


class OrchestratorState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    superstep: int = Field(default=0, ge=0)
    stall_count: int = Field(default=0, ge=0)
    replan_required: bool = False
    task_ledger: TaskLedger
    nodes: list[TaskNode] = Field(default_factory=list)
    progress_ledger: list[ProgressEntry] = Field(default_factory=list)
    merged_artifacts: list[str] = Field(default_factory=list)
    snapshots: list[dict[str, Any]] = Field(default_factory=list)


def _orch_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise OrchestratorError("invalid_run_id", "invalid run_id")
    return logs_mgmt.get_logs_dir() / f"orch_{run_id}.json"


def _save_orch(state: OrchestratorState) -> None:
    logs_dir = logs_mgmt.get_logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    target = _orch_path(state.run_id)
    payload = state.model_dump_json(ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(dir=str(logs_dir), prefix=f".orch_{state.run_id}_", suffix=".tmp")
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


def load_orch(run_id: str) -> OrchestratorState:
    path = _orch_path(run_id)
    if not path.is_file():
        raise OrchestratorError("orch_not_found", f"no orchestrator state for run: {run_id}")
    try:
        return OrchestratorState.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except Exception as exc:
        raise OrchestratorError("corrupt_orch", f"corrupt orchestrator state: {exc}") from exc


def _check_cycles(nodes: list[TaskNode]) -> None:
    by_id = {n.id: n for n in nodes}
    if len(by_id) != len(nodes):
        raise OrchestratorError("duplicate_node", "node IDs must be unique")
    for n in nodes:
        for dep in n.depends_on:
            if dep not in by_id:
                raise OrchestratorError("unknown_dependency", f"node {n.id!r} depends on unknown node {dep!r}")
    indeg = {n.id: len(n.depends_on) for n in nodes}
    adj: dict[str, list[str]] = {n.id: [] for n in nodes}
    for n in nodes:
        for dep in n.depends_on:
            adj[dep].append(n.id)
    queue = [nid for nid, deg in indeg.items() if deg == 0]
    visited = 0
    while queue:
        cur = queue.pop(0)
        visited += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if visited != len(nodes):
        raise OrchestratorError("dependency_cycle", "dependency cycle detected in task graph")


def _take_snapshot(state: OrchestratorState, label: str) -> None:
    snap = {
        "superstep": state.superstep,
        "label": label,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stall_count": state.stall_count,
        "replan_required": state.replan_required,
        "task_ledger": state.task_ledger.model_dump(),
        "nodes": [n.model_dump() for n in state.nodes],
        "merged_artifacts": list(state.merged_artifacts),
    }
    state.snapshots.append(snap)
    if len(state.snapshots) > 20:
        state.snapshots = state.snapshots[-20:]


def _ready_nodes(state: OrchestratorState) -> list[TaskNode]:
    done_ids = {n.id for n in state.nodes if n.status in ("done", "skipped")}
    return [
        n for n in state.nodes
        if n.status == "pending" and all(d in done_ids for d in n.depends_on)
    ]


def init_orchestrator(run_id: str, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise OrchestratorError("invalid_payload", "payload must be a JSON object")
    ledger = TaskLedger.model_validate({
        "goal": payload.get("goal") or "",
        "facts": payload.get("facts") or [],
        "hypotheses": payload.get("hypotheses") or [],
        "shared_contracts": payload.get("shared_contracts") or [],
    })
    raw_nodes = payload.get("nodes") or []
    nodes = [TaskNode.model_validate(n) for n in raw_nodes]
    for node in nodes:
        node.status = "pending"
        node.agent_id = None
        node.artifacts = []
        node.attempts = 0
    _check_cycles(nodes)

    state = OrchestratorState(
        run_id=run_id,
        superstep=0,
        task_ledger=ledger,
        nodes=nodes,
    )
    _take_snapshot(state, "init")
    _save_orch(state)
    append_trace(
        run_id=run_id,
        step=0,
        event="orch_initialized",
        tool_name="orchestrator",
        args={"nodes": len(nodes), "goal": ledger.goal[:200]},
        status="active",
    )
    return {
        "run_id": run_id,
        "superstep": state.superstep,
        "node_count": len(nodes),
        "ready_nodes": [n.id for n in _ready_nodes(state)],
    }


def orch_status(run_id: str) -> dict:
    """Compact visual status overview of the cyclic task graph."""
    state = load_orch(run_id)
    counts: dict[str, int] = {}
    lines = [
        f"# Orchestrator Status — run {run_id} (superstep={state.superstep}, revision={state.task_ledger.revision})",
        f"Goal: {state.task_ledger.goal}",
        f"Stall: {state.stall_count} | Replan required: {state.replan_required}",
    ]
    for n in state.nodes:
        counts[n.status] = counts.get(n.status, 0) + 1
        deps = f" <- [{', '.join(n.depends_on)}]" if n.depends_on else ""
        wt = f" (wt: {n.branch_name})" if n.branch_name else ""
        lines.append(f"- [{n.status}] {n.id} ({n.role}): {n.title}{deps}{wt}")
    return {
        "run_id": run_id,
        "superstep": state.superstep,
        "stall_count": state.stall_count,
        "replan_required": state.replan_required,
        "counts": counts,
        "ready_nodes": [n.id for n in _ready_nodes(state)],
        "merged_artifacts": state.merged_artifacts,
        "snapshots": [s["superstep"] for s in state.snapshots],
        "status_text": "\n".join(lines),
    }


def dispatch_ready(
    run_id: str,
    *,
    repo_dir: str | None = None,
    use_worktree: bool = False,
    auto_skills: bool = True,
) -> dict:
    """LangGraph `Send`-style fan-out + upstream context injection + optional git worktree."""
    state = load_orch(run_id)
    ready = _ready_nodes(state)
    by_id = {n.id: n for n in state.nodes}

    # Check owned_paths overlap against BOTH newly ready AND currently running nodes
    active_paths: dict[str, str] = {}
    for n in state.nodes:
        if n.status == "running":
            for p in n.owned_paths:
                active_paths[p.strip().rstrip("/")] = n.id

    conflicts: list[str] = []
    for n in ready:
        for p in n.owned_paths:
            norm = p.strip().rstrip("/")
            if norm in active_paths:
                conflicts.append(f"path {norm!r} claimed by both {active_paths[norm]} and {n.id}")
            active_paths[norm] = n.id
    if conflicts:
        raise OrchestratorError("ownership_conflict", "; ".join(conflicts))

    dispatches: list[dict] = []
    for n in ready:
        n.status = "running"
        n.attempts += 1
        wt_path: str | None = None
        branch: str | None = None
        if use_worktree and repo_dir:
            repo = Path(repo_dir).expanduser().resolve()
            branch = f"agent/{run_id}/{n.id}"
            wt_dir = repo.parent / f".wt_{run_id}_{n.id}"
            proc = subprocess.run(
                ["git", "worktree", "add", "-B", branch, str(wt_dir)],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode != 0:
                raise OrchestratorError("worktree_failed", f"git worktree add failed: {proc.stderr.strip()}")
            wt_path = str(wt_dir)
            n.worktree_path = wt_path
            n.branch_name = branch

        # Propagate completed upstream artifacts & notes into downstream private brief
        upstream_outputs = [
            {
                "node_id": dep_id,
                "artifacts": by_id[dep_id].artifacts,
                "notes": by_id[dep_id].notes[-3:],
            }
            for dep_id in n.depends_on
            if dep_id in by_id
        ]

        # v10.3: Each specialist autonomously hunts its own best skills + reads .muse-direction.md
        skill_pack: dict | None = None
        if auto_skills:
            try:
                from . import skills as _skills_mod
                skill_pack = _skills_mod.auto_discover_skills(
                    f"{n.title} {n.role} {state.task_ledger.goal[:80]}",
                    top_k=2,
                    run_id=run_id,
                    # v10.5 local merge: dispatch is per-node; GitHub parallel
                    # radar stays at the auto-find entry point so a multi-node
                    # dispatch cannot burn the anonymous GitHub rate limit.
                    parallel=False,
                    allow_external=False,
                )
            except Exception:
                skill_pack = None

        locked_direction = None
        if repo_dir:
            lf = Path(repo_dir).expanduser().resolve() / ".muse-direction.md"
            if lf.is_file():
                locked_direction = lf.read_text(encoding="utf-8", errors="ignore").strip()[:500]

        dispatches.append({
            "node_id": n.id,
            "role": n.role,
            "title": n.title,
            "attempt": n.attempts,
            "owned_paths": n.owned_paths,
            "shared_contracts": state.task_ledger.shared_contracts,
            "verify_cmd": n.verify_cmd,
            "worktree_path": wt_path,
            "branch_name": branch,
            "auto_discovered_skills": skill_pack,
            "private_brief": {
                "goal": state.task_ledger.goal,
                "facts": state.task_ledger.facts,
                "locked_direction": locked_direction,
                "auto_discovered_skills": skill_pack,
                "upstream_outputs": upstream_outputs,
                "prior_notes": n.notes[-3:],
                "node": n.model_dump(),
            },
        })

    _save_orch(state)
    return {
        "run_id": run_id,
        "superstep": state.superstep,
        "dispatched_count": len(dispatches),
        "dispatches": dispatches,
    }


def record_step(run_id: str, payload: dict) -> dict:
    state = load_orch(run_id)
    node_id = payload.get("node_id")
    node_status = payload.get("node_status")
    artifacts = list(payload.get("artifacts") or [])
    note = str(payload.get("note") or "").strip()

    if node_id:
        matched = [n for n in state.nodes if n.id == node_id]
        if not matched:
            raise OrchestratorError("unknown_node", f"no node named {node_id!r}")
        node = matched[0]
        if node_status == "done":
            if node.status != "running":
                raise OrchestratorError(
                    "node_not_dispatched",
                    f"node {node_id} must be dispatched before it can be done (status={node.status})",
                )
            agent_id = str(payload.get("agent_id") or "").strip()
            if not agent_id:
                raise OrchestratorError(
                    "agent_evidence_required",
                    "done node requires agent_id from the actual executing agent",
                )
            if not artifacts:
                raise OrchestratorError(
                    "artifact_evidence_required",
                    "done node requires at least one existing artifact",
                )
            for artifact in artifacts:
                raw = Path(str(artifact)).expanduser()
                candidates = [raw] if raw.is_absolute() else [Path.cwd() / raw]
                if node.worktree_path:
                    candidates.append(Path(node.worktree_path) / raw)
                candidates.append(Path.home() / "workspace" / raw)
                if not any(candidate.exists() for candidate in candidates):
                    raise OrchestratorError(
                        "artifact_evidence_required",
                        f"done node artifact does not exist: {artifact}",
                    )
            node.agent_id = agent_id
        if node_status == "skipped" and not str(payload.get("skip_reason") or "").strip():
            raise OrchestratorError("skip_reason_required", "skipped node requires objective skip_reason")
        if node_status in ("done", "failed", "skipped", "pending"):
            node.status = node_status
        for a in artifacts:
            if a not in node.artifacts:
                node.artifacts.append(a)
            if a not in state.merged_artifacts:
                state.merged_artifacts.append(a)
        if note:
            node.notes.append(note[:500])
        if node_status == "skipped":
            node.notes.append(f"skip_reason: {payload.get('skip_reason')}"[:500])

    is_complete = bool(payload.get("is_complete", False))
    is_looping = bool(payload.get("is_looping", False))
    making_progress = bool(payload.get("making_progress", True))
    next_speaker = str(payload.get("next_speaker") or "coordinator")
    instruction = str(payload.get("instruction") or "continue")

    state.superstep += 1
    entry = ProgressEntry(
        superstep=state.superstep,
        timestamp=datetime.now(timezone.utc).isoformat(),
        is_complete=is_complete,
        is_looping=is_looping,
        making_progress=making_progress,
        next_speaker=next_speaker,
        instruction=instruction,
        node_id=node_id,
    )
    state.progress_ledger.append(entry)

    if is_looping or not making_progress:
        state.stall_count += 1
    else:
        state.stall_count = 0
    state.replan_required = state.stall_count >= 2

    _take_snapshot(state, f"step-{state.superstep}:{node_id or 'ledger'}")
    _save_orch(state)

    return {
        "run_id": run_id,
        "superstep": state.superstep,
        "stall_count": state.stall_count,
        "replan_required": state.replan_required,
        "reset_context_recommended": state.replan_required,
        "ready_nodes": [n.id for n in _ready_nodes(state)],
        "merged_artifacts": state.merged_artifacts,
    }


def retry_node(run_id: str, node_id: str, *, note: str = "") -> dict:
    """Bounded RetryPolicy: reset a failed node to pending if attempts <= max_retries."""
    state = load_orch(run_id)
    matched = [n for n in state.nodes if n.id == node_id]
    if not matched:
        raise OrchestratorError("unknown_node", f"no node named {node_id!r}")
    node = matched[0]
    if node.attempts > node.max_retries:
        raise OrchestratorError(
            "retry_exhausted",
            f"node {node_id!r} exhausted retries (attempts={node.attempts}, max_retries={node.max_retries})",
        )
    node.status = "pending"
    if note:
        node.notes.append(f"[retry #{node.attempts}] {note[:400]}")
    state.superstep += 1
    _take_snapshot(state, f"retry:{node_id}")
    _save_orch(state)
    return {
        "run_id": run_id,
        "node_id": node_id,
        "attempts": node.attempts,
        "max_retries": node.max_retries,
        "ready_nodes": [n.id for n in _ready_nodes(state)],
    }


def add_dynamic_node(run_id: str, raw_node: dict, *, replan_facts: list[str] | None = None) -> dict:
    state = load_orch(run_id)
    new_node = TaskNode.model_validate(raw_node)
    new_node.status = "pending"
    new_node.agent_id = None
    new_node.artifacts = []
    new_node.attempts = 0
    candidate_nodes = [*state.nodes, new_node]
    _check_cycles(candidate_nodes)
    state.nodes = candidate_nodes
    if replan_facts:
        for f in replan_facts:
            if f not in state.task_ledger.facts:
                state.task_ledger.facts.append(f)
        state.task_ledger.revision += 1
        state.stall_count = 0
        state.replan_required = False
    state.superstep += 1
    _take_snapshot(state, f"add-node:{new_node.id}")
    _save_orch(state)
    return {
        "run_id": run_id,
        "added_node": new_node.id,
        "superstep": state.superstep,
        "ledger_revision": state.task_ledger.revision,
        "ready_nodes": [n.id for n in _ready_nodes(state)],
    }


def join_orchestrator(
    run_id: str,
    *,
    repo_dir: str | None = None,
    merge: bool = False,
    cleanup: bool = False,
    verify_cmd: str | None = None,
) -> dict:
    """LangGraph `defer` fan-in barrier + git worktree merge + integration verify."""
    state = load_orch(run_id)
    unfinished = [n.id for n in state.nodes if n.status not in ("done", "skipped")]
    if unfinished:
        raise OrchestratorError(
            "join_not_ready",
            f"cannot join yet — unfinished nodes: {unfinished}",
        )

    if not verify_cmd or not verify_cmd.strip():
        raise OrchestratorError("verify_cmd_required", "orch join requires an integration verify_cmd")
    merged_branches: list[str] = []
    cleaned_worktrees: list[str] = []
    repo = Path(repo_dir).expanduser().resolve() if repo_dir else None

    if merge and repo is not None:
        for n in state.nodes:
            if not n.branch_name:
                continue
            proc = subprocess.run(
                ["git", "merge", "--no-ff", "-m", f"merge {n.id} ({n.role})", n.branch_name],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode != 0:
                # Abort conflicted merge cleanly so repo is not left broken
                subprocess.run(["git", "merge", "--abort"], cwd=str(repo), capture_output=True)
                raise OrchestratorError(
                    "merge_conflict",
                    f"merge conflict on branch {n.branch_name}: {(proc.stdout + proc.stderr).strip()[:300]}",
                )
            merged_branches.append(n.branch_name)

    if cleanup and repo is not None:
        for n in state.nodes:
            if n.worktree_path and Path(n.worktree_path).exists():
                subprocess.run(
                    ["git", "worktree", "remove", "--force", n.worktree_path],
                    cwd=str(repo),
                    capture_output=True,
                    timeout=30,
                )
                cleaned_worktrees.append(n.worktree_path)
            if n.branch_name:
                subprocess.run(
                    ["git", "branch", "-D", n.branch_name],
                    cwd=str(repo),
                    capture_output=True,
                    timeout=15,
                )

    verify_result: dict | None = None
    verify_ok = True
    if verify_cmd and verify_cmd.strip():
        cwd = str(repo) if repo else str(Path.cwd())
        proc = subprocess.run(
            verify_cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        verify_ok = proc.returncode == 0
        verify_result = {
            "command": verify_cmd,
            "exit_code": proc.returncode,
            "passed": verify_ok,
            "stdout_tail": (proc.stdout or "")[-1500:],
            "stderr_tail": (proc.stderr or "")[-800:],
        }

    return {
        "run_id": run_id,
        "pass": verify_ok,
        "merged_branches": merged_branches,
        "cleaned_worktrees": cleaned_worktrees,
        "merged_artifacts": state.merged_artifacts,
        "verify_result": verify_result,
    }


def rewind_superstep(run_id: str, target_superstep: int) -> dict:
    state = load_orch(run_id)
    matched = [s for s in state.snapshots if int(s["superstep"]) == int(target_superstep)]
    if not matched:
        avail = [s["superstep"] for s in state.snapshots]
        raise OrchestratorError(
            "snapshot_not_found",
            f"no snapshot for superstep {target_superstep} (available: {avail})",
        )
    snap = matched[-1]
    state.superstep = int(snap["superstep"])
    state.stall_count = int(snap["stall_count"])
    state.replan_required = bool(snap["replan_required"])
    state.task_ledger = TaskLedger.model_validate(snap["task_ledger"])
    state.nodes = [TaskNode.model_validate(n) for n in snap["nodes"]]
    state.merged_artifacts = list(snap["merged_artifacts"])
    state.snapshots = [s for s in state.snapshots if int(s["superstep"]) <= state.superstep]
    _save_orch(state)
    return {
        "run_id": run_id,
        "rewound_to": state.superstep,
        "ready_nodes": [n.id for n in _ready_nodes(state)],
    }


# ---------------------------------------------------------------- v10.1 Universal Domain-Agnostic DAG
def compute_waves(nodes: list[TaskNode]) -> list[list[str]]:
    """Compute exact topological parallel execution waves for ANY DAG."""
    _check_cycles(nodes)
    remaining = {n.id: set(n.depends_on) for n in nodes}
    order_idx = {n.id: i for i, n in enumerate(nodes)}
    waves: list[list[str]] = []
    done: set[str] = set()
    while remaining:
        ready = sorted(
            [nid for nid, deps in remaining.items() if deps.issubset(done)],
            key=lambda x: order_idx[x],
        )
        if not ready:
            raise OrchestratorError("cycle_detected", "unable to resolve topological waves")
        waves.append(ready)
        for nid in ready:
            done.add(nid)
            del remaining[nid]
    return waves


def orch_waves(run_id: str) -> dict:
    """Return topological parallel execution waves and current statuses for any initialized DAG."""
    state = load_orch(run_id)
    waves = compute_waves(state.nodes)
    by_id = {n.id: n for n in state.nodes}
    return {
        "run_id": state.run_id,
        "goal": state.task_ledger.goal,
        "wave_count": len(waves),
        "waves": [
            {
                "wave": i + 1,
                "parallel": len(w) > 1,
                "nodes": [
                    {
                        "id": nid,
                        "role": by_id[nid].role,
                        "title": by_id[nid].title,
                        "status": by_id[nid].status,
                        "owned_paths": by_id[nid].owned_paths,
                    }
                    for nid in w
                ],
            }
            for i, w in enumerate(waves)
        ],
    }


def _slug_id(raw: str, fallback: str) -> str:
    import re as _re
    s = _re.sub(r"[\s/]+", "_", raw.strip().lower())
    s = _re.sub(r"[^a-z0-9_\-一-鿿]+", "", s).strip("_-")
    return (s or fallback)[:40]


def init_universal_dag(
    run_id: str,
    *,
    kind: Literal["fanout", "diamond", "stage-gate"],
    goal: str,
    items: list[str],
    paths: list[str] | None = None,
    verify_cmd: str | None = None,
    contracts: list[str] | None = None,
) -> dict:
    """Generate and initialize a domain-agnostic Universal DAG for ANY task type.

    Supported universal topologies:
    - `fanout`:     prepare -> [item_1 .. item_N in parallel] -> verify_join
    - `diamond`:    spec -> [track_1 .. track_N in parallel] -> integrate -> verify_join
    - `stage-gate`: stage_1 -> stage_2 -> ... -> stage_N (strict sequential gates)
    """
    clean_items = [it.strip() for it in items if it and it.strip()]
    if not clean_items:
        raise OrchestratorError("invalid_items", "provide at least 1 item/track/stage")
    clean_paths = [p.strip() for p in (paths or [])]
    nodes: list[dict] = []

    if kind == "fanout":
        nodes.append({
            "id": "prepare",
            "role": "coordinator",
            "title": f"Lock shared direction, inputs & acceptance criteria for: {goal[:120]}",
            "depends_on": [],
        })
        worker_ids: list[str] = []
        for idx, item in enumerate(clean_items, 1):
            nid = f"w{idx}_{_slug_id(item, f'item{idx}')}"
            worker_ids.append(nid)
            owned = [clean_paths[idx - 1]] if idx - 1 < len(clean_paths) and clean_paths[idx - 1] else []
            nodes.append({
                "id": nid,
                "role": "worker",
                "title": item,
                "depends_on": ["prepare"],
                "owned_paths": owned,
            })
        nodes.append({
            "id": "verify_join",
            "role": "verifier",
            "title": "Aggregate all parallel outputs and run deterministic verification",
            "depends_on": worker_ids,
            "verify_cmd": verify_cmd,
        })
    elif kind == "diamond":
        nodes.append({
            "id": "spec",
            "role": "architect",
            "title": f"Define interfaces, contracts & locked direction for: {goal[:120]}",
            "depends_on": [],
        })
        track_ids: list[str] = []
        for idx, item in enumerate(clean_items, 1):
            nid = f"t{idx}_{_slug_id(item, f'track{idx}')}"
            track_ids.append(nid)
            owned = [clean_paths[idx - 1]] if idx - 1 < len(clean_paths) and clean_paths[idx - 1] else []
            nodes.append({
                "id": nid,
                "role": _slug_id(item, f"specialist_{idx}")[:30],
                "title": item,
                "depends_on": ["spec"],
                "owned_paths": owned,
            })
        nodes.append({
            "id": "integrate",
            "role": "integrator",
            "title": "Merge parallel tracks and resolve cross-module wiring",
            "depends_on": track_ids,
        })
        nodes.append({
            "id": "verify_join",
            "role": "verifier",
            "title": "Run end-to-end deterministic verification gate",
            "depends_on": ["integrate"],
            "verify_cmd": verify_cmd,
        })
    elif kind == "stage-gate":
        prev_id: str | None = None
        for idx, item in enumerate(clean_items, 1):
            nid = f"s{idx}_{_slug_id(item, f'stage{idx}')}"
            owned = [clean_paths[idx - 1]] if idx - 1 < len(clean_paths) and clean_paths[idx - 1] else []
            is_last = idx == len(clean_items)
            nodes.append({
                "id": nid,
                "role": "verifier" if is_last else "executor",
                "title": item,
                "depends_on": [prev_id] if prev_id else [],
                "owned_paths": owned,
                "verify_cmd": verify_cmd if is_last else None,
            })
            prev_id = nid
    else:
        raise OrchestratorError("invalid_kind", f"unsupported DAG kind: {kind}")

    payload = {
        "goal": goal,
        "shared_contracts": contracts or [],
        "nodes": nodes,
    }
    init_res = init_orchestrator(run_id, payload)
    wave_res = orch_waves(run_id)
    return {
        **init_res,
        "kind": kind,
        "wave_count": wave_res["wave_count"],
        "waves": wave_res["waves"],
    }
