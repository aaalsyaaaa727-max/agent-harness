"""Deterministic 5-Stage Autopilot Pipeline State Machine (v10)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import domain_router as domain_mod
from . import state as task_state
from . import verifier as verifier_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"

STAGES = ("benchmark", "direction_lock", "build", "verify", "deliver")


class PipelineError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pipe_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise PipelineError("invalid_run_id", "invalid run_id")
    return task_state.logs_dir() / f"pipeline_{run_id}.json"


def _save_pipe(data: dict) -> Path:
    task_state.logs_dir().mkdir(parents=True, exist_ok=True)
    p = _pipe_path(data["run_id"])
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _load_pipe(run_id: str) -> dict:
    p = _pipe_path(run_id)
    if not p.is_file():
        raise PipelineError("pipeline_not_found", f"no pipeline for run_id: {run_id}")
    return json.loads(p.read_text(encoding="utf-8"))


def init_pipeline(
    task: str,
    *,
    project_dir: str | None = None,
    direction: str | None = None,
    run_id: str | None = None,
) -> dict:
    if run_id:
        st = task_state.load_task_state(run_id)
    else:
        rid = uuid.uuid4().hex[:12]
        st = task_state.TaskState(run_id=rid, task=task)
        task_state.save_state(st)

    stages_state = {s: {"status": "pending", "artifact": None, "note": "", "updated_at": None} for s in STAGES}
    if direction:
        st, lock_file = task_state.lock_direction(st, direction, project_dir=project_dir, force=True)
        stages_state["direction_lock"] = {
            "status": "done",
            "artifact": lock_file,
            "note": f"locked: {direction[:120]}",
            "updated_at": _now_iso(),
        }

    domain_profile = domain_mod.classify_domain(st.task, project_dir=project_dir)
    data = {
        "run_id": st.run_id,
        "task": st.task,
        "project_dir": str(Path(project_dir).expanduser().resolve()) if project_dir else None,
        "project_scope": st.project_scope,
        "domain_profile": domain_profile,
        "created_at": _now_iso(),
        "stages": stages_state,
    }
    if _pipe_path(st.run_id).is_file():
        raise PipelineError("pipeline_exists", f"pipeline already exists for run_id: {st.run_id}")
    _save_pipe(data)
    try:
        from . import contract as contract_mod
        if contract_mod.contract_exists(st.run_id):
            contract_mod.activate_requirement(st.run_id, "pipeline_stages", {
                "type": "pipeline_used", "reason": "pipeline init was executed",
            })
    except Exception:
        pass
    return status_pipeline(st.run_id)


def _next_command_hint(data: dict, next_stage: str | None) -> str:
    rid = data["run_id"]
    pdir = data.get("project_dir") or "<project_dir>"
    dp = data.get("domain_profile") or {}
    if next_stage == "benchmark":
        q = dp.get("recommended_github_query") or data["task"][:40]
        return f'python3 -m app.cli github benchmark "{q}" --top 3'
    if next_stage == "direction_lock":
        return f'python3 -m app.cli direction lock {rid} "<已定体裁与核心风格>" --project-dir "{pdir}"'
    if next_stage == "build":
        return f'python3 -m app.cli shadow snapshot "{pdir}" --message "before-build"'
    if next_stage == "verify":
        flags = " ".join(dp.get("recommended_verifier_flags") or [])
        extra = f" {flags}" if flags else ""
        return f'python3 -m app.cli verifier checkpoint "{pdir}" --run {rid}{extra}'
    if next_stage == "deliver":
        return f'python3 -m app.cli pipeline advance {rid} --stage deliver'
    return "All 5 pipeline stages completed."


def status_pipeline(run_id: str) -> dict:
    data = _load_pipe(run_id)
    next_stage = next((s for s in STAGES if data["stages"][s]["status"] != "done"), None)
    done_count = sum(1 for s in STAGES if data["stages"][s]["status"] == "done")
    return {
        "run_id": data["run_id"],
        "task": data["task"],
        "project_dir": data.get("project_dir"),
        "project_scope": data.get("project_scope"),
        "domain_profile": data.get("domain_profile"),
        "progress": f"{done_count}/{len(STAGES)}",
        "next_stage": next_stage,
        "next_command": _next_command_hint(data, next_stage),
        "stages": data["stages"],
    }


def advance_pipeline(
    run_id: str,
    stage: str,
    *,
    artifact: str | None = None,
    note: str = "",
    run_verify: bool = False,
    test_cmd: str | None = None,
    force: bool = False,
) -> dict:
    if stage not in STAGES:
        raise PipelineError("invalid_stage", f"stage must be one of {STAGES}")
    data = _load_pipe(run_id)

    prerequisites = {
        "benchmark": (),
        "direction_lock": (),
        "build": ("benchmark", "direction_lock"),
        "verify": ("benchmark", "direction_lock", "build"),
        "deliver": ("benchmark", "direction_lock", "build", "verify"),
    }[stage]
    missing_prereq = [name for name in prerequisites if data["stages"][name]["status"] != "done"]
    if missing_prereq:
        raise PipelineError(
            "stage_order_blocked",
            f"pipeline stage {stage} requires completed stages first: {missing_prereq}",
        )
    if stage == "deliver" and data["stages"]["verify"]["status"] != "done":
        raise PipelineError(
            "verify_gate_blocked",
            "Cannot advance to 'deliver' before 'verify' stage passes deterministic checks. "
            "Run `verifier gate` / `pipeline advance <run_id> --stage verify --run-verify` first.",
        )



    # A stage is not done because a note says so.  Benchmark/build need an
    # existing artifact; direction needs the actual lock; verify needs a real
    # verification run or an existing passing report artifact.
    if stage in {"benchmark", "build"}:
        if not artifact or not Path(artifact).expanduser().exists():
            raise PipelineError(
                "artifact_evidence_required",
                f"pipeline stage {stage} requires an existing --artifact path",
            )
    if stage == "direction_lock":
        try:
            locked = task_state.load_task_state(run_id).locked_direction
        except Exception:
            locked = ""
        if not locked:
            raise PipelineError(
                "direction_not_locked",
                "pipeline direction_lock requires an actual direction lock first",
            )
    if stage == "verify" and not run_verify:
        if not artifact or not Path(artifact).expanduser().is_file():
            raise PipelineError(
                "verify_evidence_required",
                "pipeline verify requires --run-verify or an existing report --artifact",
            )
        try:
            report = json.loads(Path(artifact).expanduser().read_text(encoding="utf-8"))
        except Exception as exc:
            raise PipelineError("verify_evidence_required", f"verify report is not JSON: {exc}") from exc
        if not (report.get("pass") is True or report.get("verdict") == "PASS"):
            raise PipelineError("verify_evidence_required", "verify report does not show a passing verdict")
        if report.get("unverified"):
            raise PipelineError("verify_evidence_required", "verify report contains unverified checks")
        report_target = str(report.get("target") or "")
        if data.get("project_dir") and not report_target:
            raise PipelineError("verify_evidence_required", "verify report must name its target")
        if data.get("project_dir") and report_target and Path(report_target).expanduser().resolve() != Path(data["project_dir"]).resolve():
            raise PipelineError("verify_evidence_required", "verify report target does not match pipeline project")

    verify_result = None
    if stage == "verify" and run_verify:
        pdir = data.get("project_dir")
        if not pdir:
            raise PipelineError("missing_project_dir", "project_dir is required for --run-verify")
        verify_result = verifier_mod.verify_project(pdir, test_cmd=test_cmd, run_id=run_id)
        if verify_result["stop_denied"] or verify_result.get("unverified"):
            data["stages"]["verify"] = {
                "status": "failed",
                "artifact": artifact,
                "note": verify_result["recommendation"],
                "updated_at": _now_iso(),
            }
            _save_pipe(data)
            raise PipelineError(
                "verify_failed",
                f"Deterministic verification failed ({verify_result['failed']} failed checks): "
                + "; ".join(c["id"] + "=" + c["evidence"] for c in verify_result["checks"] if c["status"] == "FAIL"),
            )

    data["stages"][stage] = {
        "status": "done",
        "artifact": artifact,
        "note": note,
        "updated_at": _now_iso(),
    }
    _save_pipe(data)
    res = status_pipeline(run_id)
    if verify_result is not None:
        res["verify_result"] = verify_result

    # P1b: Automatic delivery reflection -> record verifier failure lessons & reusable Playbook
    if stage == "deliver":
        reflection: dict = {"lessons_recorded": 0, "playbook_saved": False}
        hist_file = task_state.logs_dir() / f"verifier_{run_id}.json"
        if hist_file.is_file():
            try:
                hist = json.loads(hist_file.read_text(encoding="utf-8"))
                failed_runs = [h for h in hist if int(h.get("failed", 0)) > 0]
                if failed_runs:
                    from . import memory as memory_mod
                    memory_mod.lesson_add(
                        domain=data.get("project_scope") or "pipeline",
                        mistake=f"Run {run_id} hit {len(failed_runs)} failed verification attempt(s) before passing.",
                        rule="Run `verifier checkpoint` early after edits and resolve placeholders/test failures before delivery.",
                        source_run_id=run_id,
                    )
                    reflection["lessons_recorded"] = 1
            except Exception:
                pass
        try:
            pb_path = task_state.logs_dir() / "playbooks.jsonl"
            pb_entry = {
                "ts": _now_iso(),
                "run_id": run_id,
                "task": data["task"],
                "project_scope": data.get("project_scope"),
                "stages_done": [s for s in STAGES if data["stages"][s]["status"] == "done"],
            }
            with pb_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(pb_entry, ensure_ascii=False) + "\n")
            reflection["playbook_saved"] = True
        except Exception:
            pass
        res["delivery_reflection"] = reflection
        try:
            from . import contract as contract_mod
            if contract_mod.contract_exists(run_id):
                contract = contract_mod.load_contract(run_id)
                req = next((r for r in contract["requirements"] if r["id"] == "pipeline_stages"), None)
                if req and req["status"] == "not_applicable":
                    contract_mod.activate_requirement(run_id, "pipeline_stages", {
                        "type": "pipeline_used", "reason": "pipeline deliver was executed",
                    })
                    req = next(r for r in contract_mod.load_contract(run_id)["requirements"] if r["id"] == "pipeline_stages")
                if req and req["status"] == "pending":
                    order = ["pending", "discovered", "selected", "loaded", "applied", "verified"]
                    payload = {
                        "type": "pipeline_stages",
                        "stages": {name: data["stages"][name]["status"] for name in STAGES},
                        "artifacts": {name: data["stages"][name].get("artifact") for name in STAGES},
                    }
                    while req["status"] != "verified":
                        nxt = order[order.index(req["status"]) + 1]
                        req = contract_mod.advance_requirement(
                            run_id, "pipeline_stages", nxt, payload, actor="ecosystem"
                        )["requirement"]
        except Exception as exc:
            res["contract_error"] = str(exc)
    return res
