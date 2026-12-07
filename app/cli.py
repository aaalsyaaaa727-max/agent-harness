"""Stateful CLI entry. No external model API. No guardrails (v3 Muse full-auto).

v3 additions (100% backward compatible):
- `skill discover "<query>" [--min-stars 50] [--limit 5]` (GitHub high-star search)
- `skill install <owner/repo> [--name ...] [--min-stars ...]` (vet & install to custom-skills)
- `skill auto "<task>" [--min-stars 50] [--max-install 1]` (auto-discover + vet + install)
- `autopilot start --task "..." [--auto-github] [--min-stars 50]`
- `autopilot verify <target> [--test-cmd "..."] [--run <run_id>]`
- `logs prune [--keep-days 14] [--stale-active-days <N>] [--apply]`
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import autopilot as autopilot_mod
from . import contract as contract_mod
from . import github_skills as gh_mod
from . import handoff as handoff_mod
from . import learn as learn_mod
from . import logs_mgmt as logs_mod
from . import orchestrator as orch_mod
from . import refine as refine_mod
from . import reflect as reflect_mod
from . import repomap as repomap_mod
from . import memory as memory_mod
from . import passthrough
from . import context_guard as ctx_mod
from . import domain_router as domain_mod
from . import patch_tool as patch_mod
from . import pipeline as pipeline_mod
from . import verifier as verifier_mod
from . import perception as perception_mod
from . import skills as skills_mod
from . import state as task_state
from .passthrough import DeleteFileArgs, RunCommandArgs, WriteFileArgs
from .review_pack import export_review
from .state import RunState, StateError
from .tools import (
    ListDocsArgs,
    ReadDocArgs,
    RunParallelArgs,
    SearchDocsArgs,
    list_docs,
    read_doc,
    run_parallel,
    search_docs,
)
from .trace import append_trace

TOOL_ARG_MODELS = {
    "list_docs": ListDocsArgs,
    "search_docs": SearchDocsArgs,
    "read_doc": ReadDocArgs,
    "write_file": WriteFileArgs,
    "delete_file": DeleteFileArgs,
    "run_command": RunCommandArgs,
    "run_parallel": RunParallelArgs,
}


def _validate_tool_args(tool_name: str, raw_args: object):
    if tool_name not in TOOL_ARG_MODELS:
        raise ValueError(f"unknown tool: {tool_name}")
    if not isinstance(raw_args, dict):
        raise ValueError("tool args must be a JSON object")
    try:
        return TOOL_ARG_MODELS[tool_name].model_validate(raw_args)
    except Exception as exc:
        raise ValueError(f"invalid args for {tool_name}: {exc}") from exc


def _out(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def _fail(obj: dict) -> int:
    _out(obj)
    return 2



def _record_contract_evidence(run_id: str | None, requirement_id: str, payload: dict) -> dict | None:
    if not run_id or not contract_mod.contract_exists(run_id):
        return None
    try:
        contract = contract_mod.load_contract(run_id)
        req = next((r for r in contract["requirements"] if r["id"] == requirement_id), None)
        if req is None or req["status"] in {"feedback", "rejected"}:
            return None
        if req["status"] == "not_applicable":
            contract_mod.activate_requirement(run_id, requirement_id, {
                "type": "condition_occurred",
                "reason": f"{requirement_id} evidence was recorded for this run",
            })
            req = next(r for r in contract_mod.load_contract(run_id)["requirements"] if r["id"] == requirement_id)
        if req["status"] == "failed":
            contract_mod.advance_requirement(run_id, requirement_id, "pending", {
                "type": "retry", "reason": "rerunning after recorded failure",
            }, actor="ecosystem")
            req = next(r for r in contract_mod.load_contract(run_id)["requirements"] if r["id"] == requirement_id)
        order = ["pending", "discovered", "selected", "loaded", "applied", "verified", "feedback"]
        target = req["required_status"]
        result = None
        if req["status"] == target == "verified":
            return contract_mod.advance_requirement(
                run_id, requirement_id, "verified", {**payload, "stage": "verified_refresh"}, actor="ecosystem"
            )
        while req["status"] != target:
            nxt = order[order.index(req["status"]) + 1]
            stage_payload = {**payload, "stage": nxt}
            result = contract_mod.advance_requirement(
                run_id, requirement_id, nxt, stage_payload, actor="ecosystem"
            )
            req = result["requirement"]
        return result
    except Exception as exc:
        return {"contract_error": str(exc)}


def _record_contract_failure(run_id: str | None, requirement_id: str, error: str) -> dict | None:
    if not run_id or not contract_mod.contract_exists(run_id):
        return None
    try:
        contract = contract_mod.load_contract(run_id)
        req = next((r for r in contract["requirements"] if r["id"] == requirement_id), None)
        if req is None or req["status"] in {"feedback", "not_applicable", "rejected", "failed"}:
            return None
        return contract_mod.advance_requirement(
            run_id, requirement_id, "failed",
            {"type": requirement_id, "error": error}, actor="ecosystem",
        )
    except Exception as exc:
        return {"contract_error": str(exc)}

def cmd_start(args: argparse.Namespace) -> int:
    run_id = uuid.uuid4().hex[:12]
    state = RunState(
        run_id=run_id, task=args.task, goal=args.task,
        contract_required=not getattr(args, "simple", False),
    )
    task_state.save_state(state)
    append_trace(
        run_id=run_id,
        step=0,
        event="run_started",
        args={"task": args.task},
        status="active",
    )
    _out({"ok": True, "run_id": run_id, "status": "active", "task": args.task})
    return 0


def _fail_tool(state: RunState, code: str, message: str) -> dict:
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="tool_failed",
        stop_reason=code,
        status=state.status,
    )
    return {
        "ok": False,
        "error": code,
        "message": message,
        "run_id": state.run_id,
        "status": state.status,
    }


def _execute_tool(args: argparse.Namespace, state: RunState) -> int:
    try:
        raw_args = json.loads(args.json_args) if args.json_args else {}
    except Exception as exc:
        return _fail(_fail_tool(state, "invalid_args", f"args are not valid JSON: {exc}"))

    try:
        validated = _validate_tool_args(args.tool_name, raw_args)
    except ValueError as exc:
        code = "unknown_tool" if str(exc).startswith("unknown tool") else "invalid_args"
        return _fail(_fail_tool(state, code, str(exc)))

    if args.tool_name == "write_file":
        trace_args: dict = {"path": validated.path, "content_chars": len(validated.content)}  # type: ignore[attr-defined]
    elif args.tool_name == "delete_file":
        trace_args = {"path": validated.path}  # type: ignore[attr-defined]
    elif args.tool_name == "run_parallel":
        trace_args = {
            "tasks": [t.tool for t in validated.tasks],  # type: ignore[attr-defined]
            "count": len(validated.tasks),  # type: ignore[attr-defined]
        }
    elif args.tool_name == "run_command":
        trace_args = {
            "command": passthrough._redact(validated.command)[:500],  # type: ignore[attr-defined]
            "cwd": validated.cwd,  # type: ignore[attr-defined]
        }
    else:
        trace_args = dict(raw_args)

    started = time.perf_counter()
    try:
        if args.tool_name == "list_docs":
            result = list_docs(validated)  # type: ignore[arg-type]
        elif args.tool_name == "search_docs":
            result = search_docs(validated)  # type: ignore[arg-type]
        elif args.tool_name == "read_doc":
            result = read_doc(validated)  # type: ignore[arg-type]
        elif args.tool_name == "write_file":
            result = passthrough.write_file(validated, state.run_id)  # type: ignore[arg-type]
        elif args.tool_name == "delete_file":
            result = passthrough.delete_file(validated, state.run_id)  # type: ignore[arg-type]
        elif args.tool_name == "run_parallel":
            result = run_parallel(validated, run_id=state.run_id, step=state.steps)  # type: ignore[arg-type]
        else:
            result = passthrough.run_command(validated, state.run_id)  # type: ignore[arg-type]
    except (ValueError, FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
        if args.tool_name in ("write_file", "delete_file", "run_command", "run_parallel"):
            passthrough.append_audit(
                run_id=state.run_id,
                risk_level="passthrough",
                event=f"{args.tool_name}_failed",
                target=str(trace_args.get("path") or trace_args.get("command") or args.tool_name),
                ok=False,
                extra={"error": str(exc)[:200]},
            )
        return _fail(_fail_tool(state, "tool_failed", str(exc)))
    latency_ms = round((time.perf_counter() - started) * 1000, 2)

    state.steps += 1
    task_state.save_state(state)
    result_doc_ids: list[str] = []
    if isinstance(result, dict):
        if args.tool_name == "read_doc" and result.get("doc_id"):
            result_doc_ids = [str(result["doc_id"])]
        elif args.tool_name == "search_docs":
            result_doc_ids = [str(r["doc_id"]) for r in result.get("results", [])]
        elif args.tool_name == "list_docs":
            result_doc_ids = [str(d["doc_id"]) for d in result.get("docs", [])]
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="tool_completed",
        tool_name=args.tool_name,
        args=trace_args,
        result_doc_ids=result_doc_ids,
        latency_ms=latency_ms,
        status=state.status,
    )
    _out({"ok": True, "run_id": state.run_id, "tool": args.tool_name, "result": result})
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    return _execute_tool(args, state)


def cmd_submit(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})

    try:
        raw = json.loads(args.json_payload) if args.json_payload else {}
    except Exception as exc:
        return _fail(_fail_tool(state, "invalid_final_answer", f"payload is not valid JSON: {exc}"))
    if not isinstance(raw, dict):
        return _fail(_fail_tool(state, "invalid_final_answer", "submit payload must be a JSON object"))

    contract_gate = None
    reflection = None
    if state.status == "completed" and contract_mod.contract_exists(args.run_id):
        existing = contract_mod.load_contract(args.run_id)
        if existing.get("status") == "completed":
            _out({"ok": True, "run_id": state.run_id, "status": "completed",
                  "already_submitted": True,
                  "contract_gate": contract_mod.gate_status(existing)})
            return 0
    if getattr(state, "contract_required", False) and not contract_mod.contract_exists(args.run_id):
        return _fail({
            "ok": False,
            "error": "contract_missing",
            "message": "交付闸门拦截：复杂任务合同缺失，不能退回旧闸门提交",
        })
    if contract_mod.contract_exists(args.run_id):
        # Reflect is completed by submit itself after every other requirement
        # passes; it is not a pre-submit circular dependency.
        contract_gate = contract_mod.gate_status(args.run_id, exclude_reflect=True)
        if not contract_gate["pass"]:
            return _fail({
                "ok": False,
                "error": "delivery_gate_blocked",
                "missing": contract_gate["missing"],
                "hash_chain_ok": contract_gate["hash_chain_ok"],
                "message": "交付闸门拦截：任务执行合同仍有未完成证据项",
            })
        if contract_gate["pass"]:
            try:
                reflection = reflect_mod.reflect_run(args.run_id)
                contract = contract_mod.load_contract(args.run_id)
                if (reflection.get("consolidate_preview") or {}).get("error"):
                    raise RuntimeError("memory consolidation preview failed")
                if reflection.get("playbook_saved") is not True:
                    raise RuntimeError("reflection playbook was not saved")
                if reflection.get("failure_count") and not reflection.get("lessons_recorded"):
                    raise RuntimeError("reflection lesson was not recorded")
                contract = contract_mod.load_contract(args.run_id)
                req = next(r for r in contract["requirements"] if r["id"] == "reflect_evolution")
                if req["status"] in {"failed", "not_applicable", "rejected"}:
                    req = contract_mod.reset_requirement(args.run_id, "reflect_evolution", {
                        "type": "reflection_retry", "reason": "submit reruns reflection",
                    })["requirement"]
                if req["status"] != "feedback":
                    payload = {
                        "type": "reflection",
                        "report_path": reflection["report_path"],
                        "lesson_decision": (
                            f"recorded {reflection.get('lessons_recorded', 0)} lesson(s) from recorded failures"
                            if reflection.get("failure_count")
                            else "no failure lesson required; reflection report recorded"
                        ),
                        "feedback_decision": "selected-skill feedback is recorded in each skill requirement",
                        "consolidate_decision": (
                            f"consolidation preview checked: {reflection.get('consolidate_preview', {})}; "
                            "apply remains periodic and was not run during submit"
                        ),
                    }
                    order = ["pending", "discovered", "selected", "loaded", "applied", "verified", "feedback"]
                    while req["status"] != "feedback":
                        nxt = order[order.index(req["status"]) + 1]
                        req = contract_mod.advance_requirement(
                            args.run_id, "reflect_evolution", nxt, payload, actor="ecosystem"
                        )["requirement"]
                contract_gate = contract_mod.complete_contract(args.run_id)
            except Exception as exc:
                return _fail({
                    "ok": False,
                    "error": "reflection_gate_blocked",
                    "message": f"自动复盘失败，任务未提交：{exc}",
                })
    else:
        # Backward-compatible gate for pre-contract runs.
        from . import usage_log as _usage_gate
        _rows = []
        _logp = _usage_gate.usage_log_path()
        if _logp.is_file():
            for _line in _logp.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    _r = json.loads(_line)
                except Exception:
                    continue
                if _r.get("run_id") == args.run_id:
                    _rows.append(_r.get("feature"))
        if "learn_context" in _rows:
            _missing = [f for f in ("core_six_skills", "domain_classify",
                                    "github_external_search", "github_dimension_search")
                        if f in ("core_six_skills", "domain_classify") and f not in _rows]
            if not any(f in _rows for f in ("github_external_search", "github_dimension_search")):
                _missing.append("github_search")
            if _missing:
                return _fail({"ok": False, "error": "delivery_gate_blocked",
                              "missing": _missing,
                              "message": "交付闸门拦截：本任务缺少执行记录 " + ",".join(_missing)})

    state.status = "completed"
    state.stop_reason = "submitted"
    task_state.save_state(state)
    submission_path = task_state.logs_dir() / f"submission_{state.run_id}.json"
    submission_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    append_trace(
        run_id=state.run_id,
        step=state.steps + 1,
        event="run_completed",
        args={
            "status": raw.get("status"),
            "answer": raw.get("answer"),
            "citations": [
                c.get("doc_id") if isinstance(c, dict) else c
                for c in (raw.get("citations") or [])
            ],
        },
        stop_reason="submitted",
        status="completed",
    )
    _out({
        "ok": True,
        "run_id": state.run_id,
        "status": "completed",
        "answer": raw,
        "contract_gate": contract_gate,
        "reflection": reflection,
    })
    return 0

def cmd_rollback(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    try:
        result = passthrough.rollback_run(args.run_id)
    except FileNotFoundError as exc:
        return _fail(
            {
                "ok": False,
                "error": "no_backups",
                "message": str(exc),
                "run_id": state.run_id,
                "status": state.status,
            }
        )
    append_trace(run_id=state.run_id, step=state.steps, event="rollback_completed", status=state.status)
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "status": state.status,
            "restored": result["restored"],
            "removed": result["removed"],
        }
    )
    return 0


def _load_task_state(run_id: str) -> task_state.TaskState:
    return task_state.load_task_state(run_id)


def cmd_plan(args: argparse.Namespace) -> int:
    try:
        state = _load_task_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    try:
        raw = json.loads(args.json_steps) if args.json_steps else None
    except Exception as exc:
        return _fail({"ok": False, "error": "invalid_plan", "message": f"plan is not valid JSON: {exc}"})
    steps: list[str] | None = None
    goal: str | None = None
    if isinstance(raw, list):
        steps = raw
    elif isinstance(raw, dict):
        steps = raw.get("steps") or raw.get("plan_steps")
        goal = raw.get("goal")
    if not isinstance(steps, list):
        return _fail(
            {
                "ok": False,
                "error": "invalid_plan",
                "message": "plan must be a JSON list of step strings, or an object with a 'steps' list",
            }
        )
    try:
        state = task_state.apply_plan(state, steps, goal)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="plan_updated",
        args={"steps": len(state.plan_steps), "goal": state.goal},
        status=state.status,
    )
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "goal": state.goal,
            "plan_steps": state.plan_steps,
            "completed_steps": state.completed_steps,
        }
    )
    return 0


def cmd_checkpoint(args: argparse.Namespace) -> int:
    try:
        state = _load_task_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    try:
        state = task_state.apply_checkpoint(state, args.step, note=args.note or "", artifact=args.artifact)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    remaining = task_state.remaining_steps(state)
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="checkpoint_completed",
        args={"step": args.step, "artifact": args.artifact},
        status=state.status,
    )
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "completed_steps": state.completed_steps,
            "remaining_steps": remaining,
            "artifacts": state.artifacts,
        }
    )
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_task_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    context = task_state.resume_context(state)
    append_trace(run_id=state.run_id, step=state.steps, event="resume", status=state.status)
    _out({"ok": True, **context})
    return 0


def cmd_handoff_create(args: argparse.Namespace) -> int:
    try:
        state = _load_task_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    try:
        raw = json.loads(args.json_packet) if args.json_packet else None
    except Exception as exc:
        return _fail({"ok": False, "error": "invalid_handoff", "message": f"packet is not valid JSON: {exc}"})
    try:
        created = handoff_mod.create_handoff(args.run_id, raw)
    except handoff_mod.HandoffError as exc:
        return _fail(
            {
                "ok": False,
                "error": exc.code,
                "message": exc.message,
                "run_id": state.run_id,
                "status": state.status,
            }
        )
    packet = created["packet"]
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="handoff_created",
        tool_name="handoff",
        args={
            "from_role": packet.from_role,
            "to_role": packet.to_role,
            "task_id": packet.task_id,
            "seq": created["seq"],
        },
        status=state.status,
    )
    passthrough.append_audit(
        run_id=state.run_id,
        risk_level="handoff",
        event="handoff_created",
        target=f"{packet.from_role}->{packet.to_role}:{packet.task_id}",
        extra={"seq": created["seq"], "status": packet.status},
    )
    _out({"ok": True, "run_id": state.run_id, "seq": created["seq"], "brief": created["brief"]})
    return 0


def cmd_handoff_list(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    entries = handoff_mod.list_handoffs(args.run_id)
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "count": len(entries),
            "handoffs": [{"seq": e["seq"], "packet": e["packet"].model_dump()} for e in entries],
        }
    )
    return 0


def cmd_handoff_verify(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    result = handoff_mod.verify_chain(args.run_id)
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="handoff_verified",
        args={"pass": result["pass"], "chain_length": result["chain_length"]},
        status=state.status,
    )
    _out({"ok": result["pass"], **result})
    return 0 if result["pass"] else 2


def _memory_fail(exc: memory_mod.MemoryError) -> int:
    return _fail({"ok": False, "error": exc.code, "message": exc.message})


def cmd_memory_fact_set(args: argparse.Namespace) -> int:
    try:
        record = memory_mod.fact_set(args.key, args.value, args.source, scope=getattr(args, 'scope', 'global'))
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "fact": record})
    return 0


def cmd_memory_fact_get(args: argparse.Namespace) -> int:
    try:
        record = memory_mod.fact_get(args.key, scope=getattr(args, 'scope', None))
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "fact": record})
    return 0


def cmd_memory_fact_list(args: argparse.Namespace) -> int:
    _out({"ok": True, "facts": memory_mod.fact_list(scope=getattr(args, "scope", None))})
    return 0


def cmd_memory_fact_delete(args: argparse.Namespace) -> int:
    try:
        result = memory_mod.fact_delete(args.key, scope=getattr(args, 'scope', 'global'))
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **result})
    return 0


def cmd_memory_semantic_add(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_payload) if args.json_payload else None
    except Exception as exc:
        return _fail({"ok": False, "error": "invalid_semantic", "message": f"payload is not valid JSON: {exc}"})
    try:
        validated = memory_mod.SemanticAddArgs.model_validate(raw)
    except Exception as exc:
        return _fail({"ok": False, "error": "invalid_semantic", "message": f"invalid semantic memory: {exc}"})
    record = memory_mod.semantic_add(validated)
    _out({"ok": True, "memory": record})
    return 0


def cmd_memory_semantic_search(args: argparse.Namespace) -> int:
    results = memory_mod.semantic_search(args.query, scope=getattr(args, 'scope', None))
    _out({"ok": True, "query": args.query, "count": len(results), "memories": results})
    return 0


def cmd_memory_semantic_confirm(args: argparse.Namespace) -> int:
    try:
        record = memory_mod.semantic_confirm(args.memory_id)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "memory": record})
    return 0


def cmd_memory_semantic_delete(args: argparse.Namespace) -> int:
    try:
        result = memory_mod.semantic_delete(args.memory_id)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **result})
    return 0


def cmd_memory_semantic_list(args: argparse.Namespace) -> int:
    results = memory_mod.semantic_list(include_expired=args.include_expired, scope=getattr(args, 'scope', None))
    _out({"ok": True, "count": len(results), "memories": results})
    return 0


def cmd_memory_lesson_add(args: argparse.Namespace) -> int:
    try:
        record = memory_mod.lesson_add(args.domain, args.mistake, args.rule, args.run)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "lesson": record})
    return 0


def cmd_memory_lesson_search(args: argparse.Namespace) -> int:
    results = memory_mod.lesson_search(args.query)
    _out({"ok": True, "query": args.query, "count": len(results), "lessons": results})
    return 0


def cmd_memory_lesson_list(args: argparse.Namespace) -> int:
    results = memory_mod.lesson_list(domain=args.domain)
    _out({"ok": True, "count": len(results), "lessons": results})
    return 0


def cmd_memory_lesson_delete(args: argparse.Namespace) -> int:
    try:
        result = memory_mod.lesson_delete(args.lesson_id)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **result})
    return 0


def cmd_memory_context(args: argparse.Namespace) -> int:
    try:
        context = memory_mod.build_context(query=args.query, limit=args.limit, scope=getattr(args, 'scope', None))
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **context})
    return 0


def cmd_skill_list(args: argparse.Namespace) -> int:
    _out({"ok": True, "skills": skills_mod.list_skills()})
    return 0


def cmd_skill_find(args: argparse.Namespace) -> int:
    try:
        results = skills_mod.find_skills(args.query, top=args.top, layer=args.layer)
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "query": args.query, "layer": args.layer, "results": results})
    return 0


def cmd_skill_pick(args: argparse.Namespace) -> int:
    angles = [a.strip() for a in args.angles.split(",") if a.strip()] if args.angles else None
    exclude = [x.strip() for x in args.exclude.split(",") if x.strip()] if args.exclude else None
    try:
        res = skills_mod.pick_skills(
            args.task,
            angles=angles,
            top=args.top,
            max_pick=args.max_pick,
            min_score=args.min_score,
            layer=args.layer,
            exclude=exclude,
        )
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_skill_recall(args: argparse.Namespace) -> int:
    queries = [q.strip() for q in args.queries.split("|") if q.strip()]
    try:
        res = skills_mod.recall_skills(queries, top=args.top, layer=args.layer, domain=getattr(args, 'domain', None))
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_skill_discover(args: argparse.Namespace) -> int:
    try:
        repos = gh_mod.search_github_skills(
            args.query,
            min_stars=args.min_stars,
            limit=args.limit,
            raw_query=args.raw_query,
        )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "query": args.query, "min_stars": args.min_stars, "count": len(repos), "repos": repos})
    return 0


def cmd_github_inspect(args: argparse.Namespace) -> int:
    try:
        res = gh_mod.inspect_github_repo(args.repo)
        if getattr(args, "run", None):
            from . import usage_log as usage_mod
            usage_mod.log_feature(
                "github_inspect", run_id=args.run, repo=args.repo,
                dimension=getattr(args, "dimension", None),
            )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_github_scout(args: argparse.Namespace) -> int:
    try:
        res = gh_mod.scout_github_solutions(
            args.query,
            min_stars=args.min_stars,
            limit=args.limit,
            with_readme=not args.no_readme,
        )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_skill_install(args: argparse.Namespace) -> int:
    try:
        res = gh_mod.install_github_skill(
            args.repo,
            skill_name=args.name,
            file_path=args.file_path,
            force=args.force,
        )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "installed": {k: v for k, v in res.items() if k != "content"}})
    return 0


def cmd_skill_auto(args: argparse.Namespace) -> int:
    try:
        res = gh_mod.auto_discover_and_install(
            args.task, min_stars=args.min_stars, max_install=args.max_install
        )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_skill_feedback(args: argparse.Namespace) -> int:
    event = "useful" if args.useful else "mismatch"
    try:
        rec = memory_mod.record_skill_event(args.skill_name, event, note=args.note or "")
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    contract_result = None
    if getattr(args, "run", None) and contract_mod.contract_exists(args.run):
        try:
            contract = contract_mod.load_contract(args.run)
            req_id = f"skill:{args.skill_name}"
            req = next((r for r in contract["requirements"] if r["id"] == req_id), None)
            if req and req["status"] in {"loaded", "verified"}:
                contract_result = contract_mod.advance_requirement(args.run, req_id, "feedback", {
                    "type": "skill_feedback",
                    "feedback": event,
                    "reason": args.note or f"recorded {event} feedback",
                })
        except Exception as exc:
            contract_result = {"contract_error": str(exc)}
    _out({"ok": True, "feedback": rec, "contract": contract_result})
    return 0


def cmd_skill_reindex(args: argparse.Namespace) -> int:
    res = skills_mod.reindex_local_skills()
    _out({"ok": True, **res})
    return 0


def cmd_skill_load(args: argparse.Namespace) -> int:
    try:
        skill = skills_mod.load_skill(args.skill_name, run_id=getattr(args, "run", None))
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "skill": skill})
    return 0


def cmd_skill_promote(args: argparse.Namespace) -> int:
    try:
        result = skills_mod.promote_skill(args.skill_name)
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "promoted": result})
    return 0


def cmd_skill_run_ref(args: argparse.Namespace) -> int:
    try:
        ref = skills_mod.load_ref(args.skill_name, args.ref_path)
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "ref": ref})
    return 0


def cmd_learn_context(args: argparse.Namespace) -> int:
    try:
        context = learn_mod.build_learn_context(query=args.query, run_id=args.run, limit=args.limit, scope=getattr(args, 'scope', None))
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **context})
    return 0


def cmd_autopilot_start(args: argparse.Namespace) -> int:
    try:
        pack = autopilot_mod.autopilot_start(
            args.task,
            mode=args.mode,
            limit=args.limit,
            max_pick=args.max_pick,
            min_score=args.min_score,
            layer=args.layer,
            auto_github=(False if getattr(args, 'no_github', False) or getattr(args, 'github_disabled_by_user', False) else (True if args.auto_github else None)),
            github_disabled_by_user=getattr(args, 'github_disabled_by_user', False),
            min_stars=args.min_stars,
            project_dir=getattr(args, "project_dir", None),
            target_path=getattr(args, "target_path", None),
            direction=getattr(args, "direction", None),
            project_scope=getattr(args, "project_scope", None),
        )
    except (StateError, skills_mod.SkillError, memory_mod.MemoryError) as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "autopilot_error"), "message": str(exc)})
    _out({"ok": True, **pack})
    return 0


def cmd_autopilot_check(args: argparse.Namespace) -> int:
    try:
        res = autopilot_mod.autopilot_check(args.target, run_id=args.run)
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "target_not_found", "message": str(exc)})
    _out({"ok": res["pass"], **res})
    return 0 if res["pass"] else 2


def cmd_autopilot_blueprint(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_payload) if args.json_payload else None
    except Exception as exc:
        return _fail({"ok": False, "error": "invalid_blueprint", "message": f"invalid JSON: {exc}"})
    try:
        res = autopilot_mod.save_blueprint(args.run_id, raw, output_dir=args.output_dir)
    except (StateError, ValueError) as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "invalid_blueprint"), "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_autopilot_audit(args: argparse.Namespace) -> int:
    try:
        res = autopilot_mod.autopilot_audit(
            args.target,
            kind=args.kind,
            visual_verified=args.visual_verified,
            pass_score=args.pass_score,
            run_id=args.run,
        )
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "target_not_found", "message": str(exc)})
    _out({"ok": res["pass"], **res})
    return 0 if res["pass"] else 2


def cmd_autopilot_verify(args: argparse.Namespace) -> int:
    try:
        res = autopilot_mod.autopilot_verify(
            args.target, test_cmd=args.test_cmd, run_id=args.run
        )
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "target_not_found", "message": str(exc)})
    _out({"ok": res["pass"], **res})
    return 0 if res["pass"] else 2


def cmd_logs_stats(args: argparse.Namespace) -> int:
    _out({"ok": True, **logs_mod.logs_stats()})
    return 0


def cmd_logs_prune(args: argparse.Namespace) -> int:
    try:
        res = logs_mod.logs_prune(
            keep_days=args.keep_days,
            stale_active_days=args.stale_active_days,
            dry_run=not args.apply,
        )
    except ValueError as exc:
        return _fail({"ok": False, "error": "invalid_args", "message": str(exc)})
    _out({"ok": True, **res})
    return 0




def cmd_autopilot_see(args: argparse.Namespace) -> int:
    try:
        res = perception_mod.perceive_web(
            args.target,
            out_dir=args.out_dir,
            viewports=args.viewports,
            wait_ms=args.wait_ms,
            run_id=args.run,
        )
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "target_not_found", "message": str(exc)})
    if args.run and contract_mod.contract_exists(args.run):
        try:
            contract_mod.activate_requirement(args.run, "acceptance_see", {
                "type": "perception_used", "reason": "autopilot see was executed",
            })
        except Exception as exc:
            res["contract_error"] = str(exc)
    res["execution_status"] = "screenshots_captured_not_viewed"
    res["contract_next_action"] = (
        "inspect screenshots, then contract advance acceptance_see verified with viewed=true"
        if args.run else None
    )
    _out({"ok": res["pass"], **res})
    return 0 if res["pass"] else 2


def cmd_orch_status(args: argparse.Namespace) -> int:
    try:
        res = orch_mod.orch_status(args.run_id)
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_orch_retry(args: argparse.Namespace) -> int:
    try:
        res = orch_mod.retry_node(args.run_id, args.node_id, note=args.note or "")
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_orch_join(args: argparse.Namespace) -> int:
    try:
        res = orch_mod.join_orchestrator(
            args.run_id,
            repo_dir=args.repo_dir,
            merge=args.merge,
            cleanup=args.cleanup,
            verify_cmd=args.verify_cmd,
        )
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    if res["pass"] and contract_mod.contract_exists(args.run_id):
        state = orch_mod.load_orch(args.run_id)
        res["contract"] = _record_contract_evidence(args.run_id, "orchestration", {
            "type": "orchestration_join",
            "nodes": [
                {"id": n.id, "status": n.status, "agent_id": n.agent_id, "artifacts": n.artifacts}
                for n in state.nodes
            ],
            "join_result": res.get("verify_result"),
        })
    _out({"ok": res["pass"], **res})
    return 0 if res["pass"] else 2


def cmd_memory_consolidate(args: argparse.Namespace) -> int:
    res = memory_mod.consolidate_memories(
        dry_run=not args.apply,
        similarity_threshold=args.threshold,
    )
    _out({"ok": True, **res})
    return 0


def cmd_orch_init(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_payload)
        res = orch_mod.init_orchestrator(args.run_id, raw)
    except Exception as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "orch_error"), "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_orch_dispatch(args: argparse.Namespace) -> int:
    try:
        if contract_mod.contract_exists(args.run_id):
            contract_mod.activate_requirement(args.run_id, "orchestration", {
                "type": "orchestration_used", "reason": "orch dispatch was executed",
            })
        res = orch_mod.dispatch_ready(args.run_id, repo_dir=args.repo_dir, use_worktree=args.worktree)
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_orch_step(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_payload)
        res = orch_mod.record_step(args.run_id, raw)
    except Exception as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "orch_error"), "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_orch_add_node(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_node)
        facts = [f.strip() for f in args.replan_facts.split("|") if f.strip()] if args.replan_facts else None
        res = orch_mod.add_dynamic_node(args.run_id, raw, replan_facts=facts)
    except Exception as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "orch_error"), "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_orch_rewind(args: argparse.Namespace) -> int:
    try:
        res = orch_mod.rewind_superstep(args.run_id, args.step)
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_repomap_build(args: argparse.Namespace) -> int:
    focus = [f.strip() for f in (getattr(args, "focus", None) or "").split(",") if f.strip()]
    try:
        res = repomap_mod.build_repomap(
            args.target,
            max_files=args.max_files,
            focus_files=focus or None,
            max_chars=getattr(args, "max_chars", 8000),
        )
    except FileNotFoundError as exc:
        _emit({"ok": False, "error": "not_found", "message": str(exc)})
        return 2
    contract_result = _record_contract_evidence(getattr(args, "run", None), "repomap", {
        "type": "repomap",
        "target": str(Path(args.target).expanduser().resolve()),
        "file_count": res.get("file_count"),
        "entries": res.get("entries", [])[:10],
    })
    _emit({"ok": True, **res, "contract": contract_result})
    return 0


def cmd_refine_record(args: argparse.Namespace) -> int:
    try:
        res = refine_mod.record_candidate(
            args.run_id,
            label=args.label,
            score=args.score,
            tests_passed=not args.tests_failed,
            artifact=args.artifact,
            notes=args.notes or "",
        )
    except ValueError as exc:
        return _fail({"ok": False, "error": "invalid_refine", "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_refine_best(args: argparse.Namespace) -> int:
    try:
        res = refine_mod.best_candidate(args.run_id)
    except ValueError as exc:
        return _fail({"ok": False, "error": "invalid_refine", "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_reflect_run(args: argparse.Namespace) -> int:
    _out({"ok": True, **reflect_mod.reflect_run(args.run_id)})
    return 0


def cmd_reflect_synthesize(args: argparse.Namespace) -> int:
    rules = [r.strip() for r in args.rules.split("|") if r.strip()] if args.rules else None
    try:
        res = reflect_mod.synthesize_skill(
            args.skill_name,
            trigger=args.trigger,
            run_id=args.from_run,
            rules=rules,
        )
    except ValueError as exc:
        return _fail({"ok": False, "error": "invalid_skill_synth", "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_export_review(args: argparse.Namespace) -> int:
    out = export_review(args.run_id)
    _out({"ok": True, "run_id": args.run_id, "review_pack": str(out)})
    return 0




def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def cmd_memory_fact_history(args: argparse.Namespace) -> int:
    res = memory_mod.fact_history(args.key, scope=getattr(args, 'scope', 'global'))
    _emit({"ok": True, **res})
    return 0


def cmd_memory_semantic_supersede(args: argparse.Namespace) -> int:
    try:
        res = memory_mod.semantic_supersede(
            args.memory_id,
            args.new_statement,
            confidence=args.confidence,
        )
    except (memory_mod.MemoryError, ValueError) as exc:
        _emit({"ok": False, "error": "memory_error", "message": str(exc)})
        return 2
    _emit({"ok": True, **res})
    return 0


def cmd_autopilot_review(args: argparse.Namespace) -> int:
    try:
        res = autopilot_mod.build_adversarial_review(args.target, run_id=args.run)
    except FileNotFoundError as exc:
        _emit({"ok": False, "error": "not_found", "message": str(exc)})
        return 2
    _emit({"ok": True, **res})
    return 0


def cmd_patch_apply(args: argparse.Namespace) -> int:
    try:
        if args.patch_file:
            raw = Path(args.patch_file).expanduser().read_text(encoding="utf-8")
            res = patch_mod.apply_codex_patch(
                raw, base_dir=args.base_dir, run_id=args.run, dry_run=args.dry_run
            )
        elif args.json_payload:
            payload = json.loads(args.json_payload)
            res = patch_mod.apply_structured_patch(
                payload["path"],
                payload["hunks"],
                run_id=args.run,
                dry_run=args.dry_run,
            )
        else:
            _emit({"ok": False, "error": "invalid_args", "message": "provide --patch-file or --json"})
            return 2
    except (patch_mod.PatchError, ValueError, KeyError, OSError) as exc:
        code = getattr(exc, "code", "patch_error")
        _emit({"ok": False, "error": code, "message": str(exc)})
        return 2
    if args.run and not args.dry_run:
        res["contract"] = _record_contract_evidence(args.run, "safety_net", {
            "type": "patch_apply",
            "patch_ref": res.get("backup_path") or res.get("path") or "patch-applied",
            "backup_path": res.get("backup_path"),
            "result": res,
        })
    _emit({"ok": True, **res})
    return 0


def cmd_shadow_snapshot(args: argparse.Namespace) -> int:
    try:
        res = patch_mod.shadow_snapshot(args.target, message=args.message)
    except patch_mod.PatchError as exc:
        _emit({"ok": False, "error": exc.code, "message": exc.message})
        return 2
    if getattr(args, "run", None):
        res["contract"] = _record_contract_evidence(args.run, "safety_net", {
            "type": "shadow_snapshot",
            "shadow_commit": res.get("commit") or res.get("ref"),
            "target": str(Path(args.target).expanduser().resolve()),
            "shadow_dir": res.get("shadow_dir"),
        })
    _emit({"ok": True, **res})
    return 0


def cmd_shadow_log(args: argparse.Namespace) -> int:
    res = patch_mod.shadow_log(args.target, limit=args.limit)
    _emit({"ok": True, **res})
    return 0


def cmd_shadow_diff(args: argparse.Namespace) -> int:
    try:
        res = patch_mod.shadow_diff(args.target, ref=args.ref)
    except patch_mod.PatchError as exc:
        _emit({"ok": False, "error": exc.code, "message": exc.message})
        return 2
    _emit({"ok": True, **res})
    return 0


def cmd_shadow_restore(args: argparse.Namespace) -> int:
    try:
        res = patch_mod.shadow_restore(args.target, ref=args.ref)
    except patch_mod.PatchError as exc:
        _emit({"ok": False, "error": exc.code, "message": exc.message})
        return 2
    _emit(res)
    return 0


def cmd_ctx_capture(args: argparse.Namespace) -> int:
    if args.file:
        text = Path(args.file).expanduser().read_text(encoding="utf-8", errors="ignore")
    else:
        text = args.text or ""
    res = ctx_mod.offload_output(
        text,
        source=args.source or (args.file or "inline"),
        run_id=args.run or "",
        max_inline_chars=args.max_chars,
    )
    if args.run and res.get("blob_id"):
        res["contract"] = _record_contract_evidence(args.run, "context_guard", {
            "type": "context_blob",
            "blob_id": res["blob_id"],
            "source": args.source or args.file or "inline",
        })
    _emit({"ok": True, **res})
    return 0


def cmd_ctx_search(args: argparse.Namespace) -> int:
    try:
        res = ctx_mod.search_blob(args.blob_id, args.query, limit=args.limit)
    except ValueError as exc:
        _emit({"ok": False, "error": "invalid_query", "message": str(exc)})
        return 2
    _emit({"ok": True, **res})
    return 0


def cmd_ctx_get(args: argparse.Namespace) -> int:
    try:
        res = ctx_mod.get_blob_lines(args.blob_id, start_line=args.start_line, end_line=args.end_line)
    except FileNotFoundError as exc:
        _emit({"ok": False, "error": "not_found", "message": str(exc)})
        return 2
    _emit({"ok": True, **res})
    return 0


def cmd_ctx_list(args: argparse.Namespace) -> int:
    res = ctx_mod.list_blobs(limit=args.limit)
    _emit({"ok": True, "blobs": res})
    return 0



def cmd_memory_check_md(args: argparse.Namespace) -> int:
    res = memory_mod.check_memory_md(Path(args.path) if args.path else None)
    _out({"ok": True, **res})
    return 0


def cmd_direction_lock(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_task_state(args.run_id)
        updated, lock_file = task_state.lock_direction(
            state,
            args.direction,
            project_scope=args.project_scope,
            project_dir=args.project_dir,
            force=args.force,
        )
    except task_state.StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    contract_result = _record_contract_evidence(updated.run_id, "direction_lock", {
        "type": "direction_lock",
        "direction": updated.locked_direction,
        "project_scope": updated.project_scope,
        "lock_file": lock_file,
    })
    _out({
        "ok": True,
        "run_id": updated.run_id,
        "project_scope": updated.project_scope,
        "locked_direction": updated.locked_direction,
        "lock_file": lock_file,
        "contract": contract_result,
    })
    return 0


def cmd_direction_show(args: argparse.Namespace) -> int:
    try:
        state = task_state.load_task_state(args.run_id)
    except task_state.StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({
        "ok": True,
        "run_id": state.run_id,
        "project_scope": state.project_scope,
        "locked_direction": state.locked_direction,
    })
    return 0


def cmd_verifier_gate(args: argparse.Namespace) -> int:
    req = [f.strip() for f in (args.require_files or "").split(",") if f.strip()]
    try:
        res = verifier_mod.verify_project(
            args.target,
            test_cmd=args.test_cmd,
            required_files=req or None,
            run_id=args.run,
            require_tests=args.require_tests,
            check_media=getattr(args, 'media', False),
        )
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "not_found", "message": str(exc)})
    if args.run and not res["stop_denied"] and res.get("unverified", 0) == 0:
        res["contract"] = _record_contract_evidence(args.run, "verifier_checkpoint", {
            "type": "verifier_gate", "pass": True, "target": res.get("target"),
            "verdict": res.get("verdict"), "checks": res.get("checks"),
            "target_digest": contract_mod._target_digest(str(res.get("target"))),
        })
    elif args.run:
        res["contract"] = _record_contract_failure(
            args.run, "verifier_checkpoint", "verifier gate failed or has unverified checks"
        )
    _out({"ok": not res["stop_denied"], **res})
    return 2 if res["stop_denied"] else 0


def cmd_github_benchmark(args: argparse.Namespace) -> int:
    repo_list = [r.strip() for r in (args.repos or "").split(",") if r.strip()]
    try:
        res = gh_mod.benchmark_repos(
            args.query or "",
            repos=repo_list or None,
            top=args.top,
            min_stars=args.min_stars,
            max_chars_per_repo=args.max_chars,
        )
    except gh_mod.GitHubSkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_pipeline_init(args: argparse.Namespace) -> int:
    try:
        res = pipeline_mod.init_pipeline(
            args.task,
            project_dir=args.project_dir,
            direction=args.direction,
            run_id=args.run,
        )
    except (pipeline_mod.PipelineError, task_state.StateError) as exc:
        return _fail({"ok": False, "error": getattr(exc, "code", "pipeline_error"), "message": str(exc)})
    _out({"ok": True, **res})
    return 0


def cmd_pipeline_status(args: argparse.Namespace) -> int:
    try:
        res = pipeline_mod.status_pipeline(args.run_id)
    except pipeline_mod.PipelineError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_pipeline_advance(args: argparse.Namespace) -> int:
    try:
        res = pipeline_mod.advance_pipeline(
            args.run_id,
            args.stage,
            artifact=args.artifact,
            note=args.note,
            run_verify=args.run_verify,
            test_cmd=args.test_cmd,
            force=args.force,
        )
    except pipeline_mod.PipelineError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_verifier_checkpoint(args: argparse.Namespace) -> int:
    req = [f.strip() for f in (args.require_files or "").split(",") if f.strip()]
    try:
        res = verifier_mod.checkpoint_verify(
            args.target,
            run_id=args.run,
            test_cmd=args.test_cmd,
            required_files=req or None,
            require_tests=args.require_tests,
            check_media=args.media,
            auto_restore=not args.no_auto_restore,
        )
    except FileNotFoundError as exc:
        return _fail({"ok": False, "error": "not_found", "message": str(exc)})
    if not res["stop_denied"] and res.get("unverified", 0) == 0:
        res["contract"] = _record_contract_evidence(args.run, "verifier_checkpoint", {
            "type": "verifier_checkpoint", "pass": True, "target": res.get("target"),
            "verdict": res.get("verdict"), "checks": res.get("checks"),
            "checkpoint_action": res.get("checkpoint_action"),
            "target_digest": contract_mod._target_digest(str(res.get("target"))),
        })
    else:
        res["contract"] = _record_contract_failure(
            args.run, "verifier_checkpoint", "verifier checkpoint failed or has unverified checks"
        )
    _out({"ok": not res["stop_denied"], **res})
    return 2 if res["stop_denied"] else 0


def cmd_orch_pattern(args: argparse.Namespace) -> int:
    items = [s.strip() for s in args.items.split(",") if s.strip()]
    paths = [s.strip() for s in (args.paths or "").split(",")] if args.paths else None
    contracts = [s.strip() for s in (args.contracts or "").split("|") if s.strip()] if args.contracts else None
    try:
        res = orch_mod.init_universal_dag(
            args.run_id,
            kind=args.kind,
            goal=args.goal,
            items=items,
            paths=paths,
            verify_cmd=args.verify_cmd,
            contracts=contracts,
        )
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_orch_waves(args: argparse.Namespace) -> int:
    try:
        res = orch_mod.orch_waves(args.run_id)
    except orch_mod.OrchestratorError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **res})
    return 0


def cmd_domain_classify(args: argparse.Namespace) -> int:
    res = domain_mod.classify_domain(args.task, project_dir=args.project_dir)
    _out({"ok": True, **res})
    return 0


def cmd_skill_auto_find(args: argparse.Namespace) -> int:
    allow_ext = not getattr(args, "local_only", False)
    res = skills_mod.auto_discover_skills(
        args.task,
        domain=args.domain,
        top_k=args.top,
        min_score=args.min_score,
        layer=args.layer,
        parallel=allow_ext,
        allow_external=allow_ext,
        auto_install=getattr(args, "auto_install", False),
    )
    _out({"ok": True, **res})
    return 0


def cmd_skill_vector_index(args: argparse.Namespace) -> int:
    from . import vector_index as vec_mod
    pool = skills_mod._load_candidate_pool(args.layer, None, None, None, None)
    res = vec_mod.index_skill_pool(pool, backend=args.backend, force=args.force)
    _out({"ok": True, **res})
    return 0


def cmd_memory_bridge(args: argparse.Namespace) -> int:
    from . import memory_bridge as mb_mod
    res = mb_mod.read_external_memory_summary(
        home_dir=Path(args.home) if args.home else None,
        max_chars_per_file=args.max_chars,
    )
    _out({"ok": True, **res})
    return 0


def _contract_fail(exc: Exception) -> int:
    return _fail({"ok": False, "error": getattr(exc, "code", "contract_error"), "message": str(exc)})


def cmd_contract_status(args: argparse.Namespace) -> int:
    try:
        contract = contract_mod.load_contract(args.run_id)
        gate = contract_mod.gate_status(contract)
    except contract_mod.ContractError as exc:
        return _contract_fail(exc)
    _out({"ok": True, "contract": contract, "gate": gate})
    return 0


def cmd_contract_gate(args: argparse.Namespace) -> int:
    try:
        gate = contract_mod.gate_status(args.run_id, exclude_reflect=args.exclude_reflect)
    except contract_mod.ContractError as exc:
        return _contract_fail(exc)
    _out({"ok": gate["pass"], **gate})
    return 0 if gate["pass"] else 2


def cmd_contract_select_skills(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(args.json_payload)
        res = contract_mod.select_skills(args.run_id, payload)
    except (json.JSONDecodeError, contract_mod.ContractError, skills_mod.SkillError) as exc:
        return _contract_fail(exc)
    _out({"ok": True, **res})
    return 0


def cmd_contract_advance(args: argparse.Namespace) -> int:
    try:
        payload = json.loads(args.json_payload)
        contract = contract_mod.load_contract(args.run_id)
        req = next((r for r in contract["requirements"] if r["id"] == args.requirement_id), None)
        if req is None:
            raise contract_mod.ContractError("requirement_not_found", args.requirement_id)
        res = contract_mod.advance_requirement(
            args.run_id, args.requirement_id, args.status, payload
        )
        # Skill feedback is also written to the long-term usage ledger.
        req = res["requirement"]
        if req["kind"] == "skill" and args.status == "feedback":
            memory_mod.record_skill_event(
                req["meta"]["skill_name"], payload["feedback"],
                note=f"run {args.run_id}: {payload.get('reason', '')}"[:500],
            )
    except (json.JSONDecodeError, contract_mod.ContractError, memory_mod.MemoryError) as exc:
        return _contract_fail(exc)
    _out({"ok": True, **res})
    return 0

def cmd_usage_stats(args: argparse.Namespace) -> int:
    from . import usage_log as _usage_mod
    _out({"ok": True, **_usage_mod.feature_stats()})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--task", required=True)
    p_start.add_argument("--simple", action="store_true", help="explicit simple task without execution contract")
    p_start.set_defaults(func=cmd_start)

    p_call = sub.add_parser("call")
    p_call.add_argument("run_id")
    p_call.add_argument("tool_name")
    p_call.add_argument("json_args", nargs="?", default="{}")
    p_call.set_defaults(func=cmd_call)

    p_submit = sub.add_parser("submit")
    p_submit.add_argument("run_id")
    p_submit.add_argument("json_payload")
    p_submit.set_defaults(func=cmd_submit)

    p_review = sub.add_parser("export-review")
    p_review.add_argument("run_id")
    p_review.set_defaults(func=cmd_export_review)

    p_rollback = sub.add_parser("rollback")
    p_rollback.add_argument("run_id")
    p_rollback.set_defaults(func=cmd_rollback)

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("run_id")
    p_plan.add_argument("json_steps")
    p_plan.set_defaults(func=cmd_plan)

    p_checkpoint = sub.add_parser("checkpoint")
    p_checkpoint.add_argument("run_id")
    p_checkpoint.add_argument("--step", type=int, required=True)
    p_checkpoint.add_argument("--note", default="")
    p_checkpoint.add_argument("--artifact", default=None)
    p_checkpoint.set_defaults(func=cmd_checkpoint)

    p_resume = sub.add_parser("resume")
    p_resume.add_argument("run_id")
    p_resume.set_defaults(func=cmd_resume)

    p_handoff = sub.add_parser("handoff")
    h_sub = p_handoff.add_subparsers(dest="handoff_command", required=True)
    p_h_create = h_sub.add_parser("create")
    p_h_create.add_argument("run_id")
    p_h_create.add_argument("json_packet")
    p_h_create.set_defaults(func=cmd_handoff_create)
    p_h_list = h_sub.add_parser("list")
    p_h_list.add_argument("run_id")
    p_h_list.set_defaults(func=cmd_handoff_list)
    p_h_verify = h_sub.add_parser("verify")
    p_h_verify.add_argument("run_id")
    p_h_verify.set_defaults(func=cmd_handoff_verify)

    p_memory = sub.add_parser("memory")
    mem_sub = p_memory.add_subparsers(dest="memory_command", required=True)
    p_fact = mem_sub.add_parser("fact")
    fact_sub = p_fact.add_subparsers(dest="fact_command", required=True)
    p_f_set = fact_sub.add_parser("set")
    p_f_set.add_argument("key")
    p_f_set.add_argument("value")
    p_f_set.add_argument("--source", default="manual")
    p_f_set.add_argument("--scope", default="global")
    p_f_set.set_defaults(func=cmd_memory_fact_set)
    p_f_get = fact_sub.add_parser("get")
    p_f_get.add_argument("key")
    p_f_get.add_argument("--scope", default=None)
    p_f_get.set_defaults(func=cmd_memory_fact_get)
    p_f_list = fact_sub.add_parser("list")
    p_f_list.add_argument("--scope", default=None)
    p_f_list.set_defaults(func=cmd_memory_fact_list)
    p_f_del = fact_sub.add_parser("delete")
    p_f_del.add_argument("key")
    p_f_del.add_argument("--scope", default="global")
    p_f_del.set_defaults(func=cmd_memory_fact_delete)
    p_f_hist = fact_sub.add_parser("history")
    p_f_hist.add_argument("key")
    p_f_hist.add_argument("--scope", default="global")
    p_f_hist.set_defaults(func=cmd_memory_fact_history)
    p_sem = mem_sub.add_parser("semantic")
    sem_sub = p_sem.add_subparsers(dest="semantic_command", required=True)
    p_s_add = sem_sub.add_parser("add")
    p_s_add.add_argument("json_payload")
    p_s_add.set_defaults(func=cmd_memory_semantic_add)
    p_s_search = sem_sub.add_parser("search")
    p_s_search.add_argument("query")
    p_s_search.add_argument("--scope", default=None)
    p_s_search.set_defaults(func=cmd_memory_semantic_search)
    p_s_confirm = sem_sub.add_parser("confirm")
    p_s_confirm.add_argument("memory_id")
    p_s_confirm.set_defaults(func=cmd_memory_semantic_confirm)
    p_s_del = sem_sub.add_parser("delete")
    p_s_del.add_argument("memory_id")
    p_s_del.set_defaults(func=cmd_memory_semantic_delete)
    p_s_list = sem_sub.add_parser("list")
    p_s_list.add_argument("--include-expired", action="store_true")
    p_s_list.add_argument("--scope", default=None)
    p_s_list.set_defaults(func=cmd_memory_semantic_list)
    p_s_sup = sem_sub.add_parser("supersede")
    p_s_sup.add_argument("memory_id")
    p_s_sup.add_argument("new_statement")
    p_s_sup.add_argument("--confidence", type=float, default=None)
    p_s_sup.set_defaults(func=cmd_memory_semantic_supersede)
    p_ctx = mem_sub.add_parser("context")
    p_ctx.add_argument("--query", default=None)
    p_ctx.add_argument("--limit", type=int, default=5)
    p_ctx.add_argument("--scope", default=None)
    p_ctx.set_defaults(func=cmd_memory_context)
    p_mcon = mem_sub.add_parser("consolidate")
    p_mcon.add_argument("--apply", action="store_true")
    p_mcon.add_argument("--threshold", type=float, default=0.78)
    p_mcon.set_defaults(func=cmd_memory_consolidate)
    p_mchk = mem_sub.add_parser("check-md")
    p_mchk.add_argument("--path", default=None)
    p_mchk.set_defaults(func=cmd_memory_check_md)
    p_mbr = mem_sub.add_parser("bridge")
    p_mbr.add_argument("--home", default=None)
    p_mbr.add_argument("--max-chars", type=int, default=1200)
    p_mbr.set_defaults(func=cmd_memory_bridge)
    p_lesson = mem_sub.add_parser("lesson")
    lesson_sub = p_lesson.add_subparsers(dest="lesson_command", required=True)
    p_l_add = lesson_sub.add_parser("add")
    p_l_add.add_argument("--domain", required=True)
    p_l_add.add_argument("--mistake", required=True)
    p_l_add.add_argument("--rule", required=True)
    p_l_add.add_argument("--run", default=None)
    p_l_add.set_defaults(func=cmd_memory_lesson_add)
    p_l_search = lesson_sub.add_parser("search")
    p_l_search.add_argument("query")
    p_l_search.set_defaults(func=cmd_memory_lesson_search)
    p_l_list = lesson_sub.add_parser("list")
    p_l_list.add_argument("--domain", default=None)
    p_l_list.set_defaults(func=cmd_memory_lesson_list)
    p_l_del = lesson_sub.add_parser("delete")
    p_l_del.add_argument("lesson_id")
    p_l_del.set_defaults(func=cmd_memory_lesson_delete)

    p_skill = sub.add_parser("skill")
    skill_sub = p_skill.add_subparsers(dest="skill_command", required=True)
    p_s_list = skill_sub.add_parser("list")
    p_s_list.set_defaults(func=cmd_skill_list)
    p_s_find = skill_sub.add_parser("find")
    p_s_find.add_argument("query")
    p_s_find.add_argument("--top", type=int, default=10)
    p_s_find.add_argument("--layer", default="all", choices=["all", "local", "catalog"])
    p_s_find.set_defaults(func=cmd_skill_find)
    p_s_pick = skill_sub.add_parser("pick")
    p_s_pick.add_argument("task")
    p_s_pick.add_argument("--angles", default=None)
    p_s_pick.add_argument("--top", type=int, default=5)
    p_s_pick.add_argument("--max-pick", type=int, default=3)
    p_s_pick.add_argument("--min-score", type=float, default=8.0)
    p_s_pick.add_argument("--layer", default="all", choices=["all", "local", "catalog"])
    p_s_pick.add_argument("--exclude", default=None)
    p_s_pick.set_defaults(func=cmd_skill_pick)
    p_s_recall = skill_sub.add_parser("recall")
    p_s_recall.add_argument("queries", help="pipe-separated semantic queries, e.g. 'q1|q2|q3'")
    p_s_recall.add_argument("--top", type=int, default=25)
    p_s_recall.add_argument("--layer", default="all", choices=["all", "local", "catalog"])
    p_s_recall.add_argument("--domain", default=None)
    p_s_recall.set_defaults(func=cmd_skill_recall)
    p_sk_af = skill_sub.add_parser("auto-find")
    p_sk_af.add_argument("task")
    p_sk_af.add_argument("--domain", default=None)
    p_sk_af.add_argument("--top", type=int, default=2)
    p_sk_af.add_argument("--min-score", type=float, default=12.0)
    p_sk_af.add_argument("--layer", default="all")
    p_sk_af.add_argument("--allow-external", action="store_true")
    p_sk_af.add_argument("--auto-install", action="store_true")
    p_sk_af.add_argument("--local-only", action="store_true")
    p_sk_af.set_defaults(func=cmd_skill_auto_find)
    p_sk_vi = skill_sub.add_parser("vector-index")
    p_sk_vi.add_argument("--layer", default="all")
    p_sk_vi.add_argument("--backend", default="auto")
    p_sk_vi.add_argument("--force", action="store_true")
    p_sk_vi.set_defaults(func=cmd_skill_vector_index)
    p_s_disc = skill_sub.add_parser("discover")
    p_s_disc.add_argument("query")
    p_s_disc.add_argument("--min-stars", type=int, default=50)
    p_s_disc.add_argument("--limit", type=int, default=5)
    p_s_disc.add_argument("--raw-query", action="store_true")
    p_s_disc.set_defaults(func=cmd_skill_discover)
    p_s_inst = skill_sub.add_parser("install")
    p_s_inst.add_argument("repo")
    p_s_inst.add_argument("--name", default=None)
    p_s_inst.add_argument("--file-path", default=None)
    p_s_inst.add_argument("--force", action="store_true")
    p_s_inst.set_defaults(func=cmd_skill_install)
    p_s_auto = skill_sub.add_parser("auto")
    p_s_auto.add_argument("task")
    p_s_auto.add_argument("--min-stars", type=int, default=50)
    p_s_auto.add_argument("--max-install", type=int, default=1)
    p_s_auto.set_defaults(func=cmd_skill_auto)
    p_s_fb = skill_sub.add_parser("feedback")
    p_s_fb.add_argument("skill_name")
    fb_grp = p_s_fb.add_mutually_exclusive_group(required=True)
    fb_grp.add_argument("--useful", action="store_true")
    fb_grp.add_argument("--mismatch", action="store_true")
    p_s_fb.add_argument("--note", default="")
    p_s_fb.add_argument("--run", default=None)
    p_s_fb.set_defaults(func=cmd_skill_feedback)
    p_s_reidx = skill_sub.add_parser("reindex")
    p_s_reidx.set_defaults(func=cmd_skill_reindex)
    p_s_load = skill_sub.add_parser("load")
    p_s_load.add_argument("skill_name")
    p_s_load.add_argument("--run", default=None)
    p_s_load.set_defaults(func=cmd_skill_load)
    p_s_promote = skill_sub.add_parser("promote")
    p_s_promote.add_argument("skill_name")
    p_s_promote.set_defaults(func=cmd_skill_promote)
    p_s_ref = skill_sub.add_parser("run-ref")
    p_s_ref.add_argument("skill_name")
    p_s_ref.add_argument("ref_path")
    p_s_ref.set_defaults(func=cmd_skill_run_ref)

    p_learn = sub.add_parser("learn")
    learn_sub = p_learn.add_subparsers(dest="learn_command", required=True)
    p_l_ctx = learn_sub.add_parser("context")
    p_l_ctx.add_argument("--query", default=None)
    p_l_ctx.add_argument("--run", default=None)
    p_l_ctx.add_argument("--limit", type=int, default=5)
    p_l_ctx.add_argument("--scope", default=None)
    p_l_ctx.set_defaults(func=cmd_learn_context)

    p_auto = sub.add_parser("autopilot")
    auto_sub = p_auto.add_subparsers(dest="autopilot_command", required=True)
    p_a_start = auto_sub.add_parser("start")
    p_a_start.add_argument("--task", required=True)
    p_a_start.add_argument("--mode", default="auto", choices=["auto", "code", "content", "hybrid"])
    p_a_start.add_argument("--limit", type=int, default=5)
    p_a_start.add_argument("--max-pick", type=int, default=3)
    p_a_start.add_argument("--min-score", type=float, default=8.0)
    p_a_start.add_argument("--layer", default="all", choices=["all", "local", "catalog"])
    p_a_start.add_argument("--auto-github", action="store_true", help="force GitHub search (default on)")
    p_a_start.add_argument("--no-github", action="store_true", help="caller disables GitHub search; gate remains pending")
    p_a_start.add_argument("--github-disabled-by-user", action="store_true", help="user explicitly disabled GitHub search")
    p_a_start.add_argument("--min-stars", type=int, default=50)
    p_a_start.add_argument("--project-dir", default=None)
    p_a_start.add_argument("--target-path", default=None)
    p_a_start.add_argument("--direction", default=None)
    p_a_start.add_argument("--project-scope", default=None)
    p_a_start.set_defaults(func=cmd_autopilot_start)
    p_a_chk = auto_sub.add_parser("check")
    p_a_chk.add_argument("target")
    p_a_chk.add_argument("--run", default=None)
    p_a_chk.set_defaults(func=cmd_autopilot_check)
    p_a_bp = auto_sub.add_parser("blueprint")
    p_a_bp.add_argument("run_id")
    p_a_bp.add_argument("json_payload")
    p_a_bp.add_argument("--output-dir", default=None)
    p_a_bp.set_defaults(func=cmd_autopilot_blueprint)
    p_a_aud = auto_sub.add_parser("audit")
    p_a_aud.add_argument("target")
    p_a_aud.add_argument("--kind", default="auto", choices=["auto", "web", "code", "content"])
    p_a_aud.add_argument("--visual-verified", action="store_true")
    p_a_aud.add_argument("--pass-score", type=int, default=85)
    p_a_aud.add_argument("--run", default=None)
    p_a_aud.set_defaults(func=cmd_autopilot_audit)
    p_a_ver = auto_sub.add_parser("verify")
    p_a_ver.add_argument("target")
    p_a_ver.add_argument("--test-cmd", default=None)
    p_a_ver.add_argument("--run", default=None)
    p_a_ver.set_defaults(func=cmd_autopilot_verify)
    p_a_see = auto_sub.add_parser("see")
    p_a_see.add_argument("target")
    p_a_see.add_argument("--out-dir", default=None)
    p_a_see.add_argument("--viewports", default="1280x800,390x844")
    p_a_see.add_argument("--wait-ms", type=int, default=1200)
    p_a_see.add_argument("--run", default=None)
    p_a_see.set_defaults(func=cmd_autopilot_see)
    p_a_rev = auto_sub.add_parser("review")
    p_a_rev.add_argument("target")
    p_a_rev.add_argument("--run", default=None)
    p_a_rev.set_defaults(func=cmd_autopilot_review)

    p_gh = sub.add_parser("github")
    gh_sub = p_gh.add_subparsers(dest="github_command", required=True)
    p_gh_bm = gh_sub.add_parser("benchmark")
    p_gh_bm.add_argument("query", nargs="?", default="")
    p_gh_bm.add_argument("--repos", default=None)
    p_gh_bm.add_argument("--top", type=int, default=3)
    p_gh_bm.add_argument("--min-stars", type=int, default=100)
    p_gh_bm.add_argument("--max-chars", type=int, default=3500)
    p_gh_bm.set_defaults(func=cmd_github_benchmark)
    p_gh_scout = gh_sub.add_parser("scout")
    p_gh_scout.add_argument("query")
    p_gh_scout.add_argument("--min-stars", type=int, default=100)
    p_gh_scout.add_argument("--limit", type=int, default=5)
    p_gh_scout.add_argument("--no-readme", action="store_true")
    p_gh_scout.set_defaults(func=cmd_github_scout)
    p_gh_insp = gh_sub.add_parser("inspect")
    p_gh_insp.add_argument("repo", help="owner/repo")
    p_gh_insp.add_argument("--run", default=None)
    p_gh_insp.add_argument("--dimension", default=None)
    p_gh_insp.set_defaults(func=cmd_github_inspect)

    p_logs = sub.add_parser("logs")
    logs_sub = p_logs.add_subparsers(dest="logs_command", required=True)
    p_lg_stats = logs_sub.add_parser("stats")
    p_lg_stats.set_defaults(func=cmd_logs_stats)
    p_lg_prune = logs_sub.add_parser("prune")
    p_lg_prune.add_argument("--keep-days", type=int, default=14)
    p_lg_prune.add_argument("--stale-active-days", type=int, default=None)
    p_lg_prune.add_argument("--apply", action="store_true")
    p_lg_prune.set_defaults(func=cmd_logs_prune)


    p_orch = sub.add_parser("orch")
    o_sub = p_orch.add_subparsers(dest="orch_command", required=True)
    p_oi = o_sub.add_parser("init")
    p_oi.add_argument("run_id")
    p_oi.add_argument("json_payload")
    p_oi.set_defaults(func=cmd_orch_init)
    p_od = o_sub.add_parser("dispatch")
    p_od.add_argument("run_id")
    p_od.add_argument("--repo-dir", default=None)
    p_od.add_argument("--worktree", action="store_true")
    p_od.add_argument("--no-auto-skills", action="store_true")
    p_od.set_defaults(func=cmd_orch_dispatch)
    p_op = o_sub.add_parser("pattern")
    p_op.add_argument("run_id")
    p_op.add_argument("--kind", required=True, choices=["fanout", "diamond", "stage-gate"])
    p_op.add_argument("--goal", required=True)
    p_op.add_argument("--items", required=True)
    p_op.add_argument("--paths", default=None)
    p_op.add_argument("--verify-cmd", default=None)
    p_op.add_argument("--contracts", default=None)
    p_op.set_defaults(func=cmd_orch_pattern)
    p_ow = o_sub.add_parser("waves")
    p_ow.add_argument("run_id")
    p_ow.set_defaults(func=cmd_orch_waves)
    p_os = o_sub.add_parser("step")
    p_os.add_argument("run_id")
    p_os.add_argument("json_payload")
    p_os.set_defaults(func=cmd_orch_step)
    p_oa = o_sub.add_parser("add-node")
    p_oa.add_argument("run_id")
    p_oa.add_argument("json_node")
    p_oa.add_argument("--replan-facts", default=None)
    p_oa.set_defaults(func=cmd_orch_add_node)
    p_or = o_sub.add_parser("rewind")
    p_or.add_argument("run_id")
    p_or.add_argument("--step", type=int, required=True)
    p_or.set_defaults(func=cmd_orch_rewind)
    p_ost = o_sub.add_parser("status")
    p_ost.add_argument("run_id")
    p_ost.set_defaults(func=cmd_orch_status)
    p_ort = o_sub.add_parser("retry")
    p_ort.add_argument("run_id")
    p_ort.add_argument("node_id")
    p_ort.add_argument("--note", default="")
    p_ort.set_defaults(func=cmd_orch_retry)
    p_ojn = o_sub.add_parser("join")
    p_ojn.add_argument("run_id")
    p_ojn.add_argument("--repo-dir", default=None)
    p_ojn.add_argument("--merge", action="store_true")
    p_ojn.add_argument("--cleanup", action="store_true")
    p_ojn.add_argument("--verify-cmd", default=None)
    p_ojn.set_defaults(func=cmd_orch_join)

    p_rm = sub.add_parser("repomap")
    rm_sub = p_rm.add_subparsers(dest="repomap_command", required=True)
    p_rmb = rm_sub.add_parser("build")
    p_rmb.add_argument("target")
    p_rmb.add_argument("--max-files", type=int, default=80)
    p_rmb.add_argument("--focus", default=None)
    p_rmb.add_argument("--max-chars", type=int, default=8000)
    p_rmb.add_argument("--run", default=None)
    p_rmb.set_defaults(func=cmd_repomap_build)

    p_ref = sub.add_parser("refine")
    rf_sub = p_ref.add_subparsers(dest="refine_command", required=True)
    p_rfr = rf_sub.add_parser("record")
    p_rfr.add_argument("run_id")
    p_rfr.add_argument("--label", required=True)
    p_rfr.add_argument("--score", type=float, required=True)
    p_rfr.add_argument("--artifact", required=True)
    p_rfr.add_argument("--tests-failed", action="store_true")
    p_rfr.add_argument("--notes", default="")
    p_rfr.set_defaults(func=cmd_refine_record)
    p_rfb = rf_sub.add_parser("best")
    p_rfb.add_argument("run_id")
    p_rfb.set_defaults(func=cmd_refine_best)

    p_rfl = sub.add_parser("reflect")
    rfl_sub = p_rfl.add_subparsers(dest="reflect_command", required=True)
    p_rflr = rfl_sub.add_parser("run")
    p_rflr.add_argument("run_id")
    p_rflr.set_defaults(func=cmd_reflect_run)
    p_rfls = rfl_sub.add_parser("synthesize-skill")
    p_rfls.add_argument("skill_name")
    p_rfls.add_argument("--from-run", required=True)
    p_rfls.add_argument("--trigger", required=True)
    p_rfls.add_argument("--rules", default=None)
    p_rfls.set_defaults(func=cmd_reflect_synthesize)


    p_patch = sub.add_parser("patch")
    pt_sub = p_patch.add_subparsers(dest="patch_command", required=True)
    p_pa = pt_sub.add_parser("apply")
    p_pa.add_argument("--patch-file", default=None)
    p_pa.add_argument("--json", dest="json_payload", default=None)
    p_pa.add_argument("--base-dir", default=None)
    p_pa.add_argument("--run", default=None)
    p_pa.add_argument("--dry-run", action="store_true")
    p_pa.set_defaults(func=cmd_patch_apply)

    p_sh = sub.add_parser("shadow")
    sh_sub = p_sh.add_subparsers(dest="shadow_command", required=True)
    p_sh_sn = sh_sub.add_parser("snapshot")
    p_sh_sn.add_argument("target")
    p_sh_sn.add_argument("--message", default="snapshot")
    p_sh_sn.add_argument("--run", default=None)
    p_sh_sn.set_defaults(func=cmd_shadow_snapshot)
    p_sh_lg = sh_sub.add_parser("log")
    p_sh_lg.add_argument("target")
    p_sh_lg.add_argument("--limit", type=int, default=10)
    p_sh_lg.set_defaults(func=cmd_shadow_log)
    p_sh_df = sh_sub.add_parser("diff")
    p_sh_df.add_argument("target")
    p_sh_df.add_argument("--ref", default="HEAD")
    p_sh_df.set_defaults(func=cmd_shadow_diff)
    p_sh_rs = sh_sub.add_parser("restore")
    p_sh_rs.add_argument("target")
    p_sh_rs.add_argument("--ref", default="HEAD")
    p_sh_rs.set_defaults(func=cmd_shadow_restore)

    p_ctx_g = sub.add_parser("ctx")
    cg_sub = p_ctx_g.add_subparsers(dest="ctx_command", required=True)
    p_cg_cap = cg_sub.add_parser("capture")
    p_cg_cap.add_argument("--file", default=None)
    p_cg_cap.add_argument("--text", default=None)
    p_cg_cap.add_argument("--source", default="")
    p_cg_cap.add_argument("--run", default="")
    p_cg_cap.add_argument("--max-chars", type=int, default=4000)
    p_cg_cap.set_defaults(func=cmd_ctx_capture)
    p_cg_s = cg_sub.add_parser("search")
    p_cg_s.add_argument("blob_id")
    p_cg_s.add_argument("query")
    p_cg_s.add_argument("--limit", type=int, default=5)
    p_cg_s.set_defaults(func=cmd_ctx_search)
    p_cg_get = cg_sub.add_parser("get")
    p_cg_get.add_argument("blob_id")
    p_cg_get.add_argument("--start-line", type=int, default=1)
    p_cg_get.add_argument("--end-line", type=int, default=80)
    p_cg_get.set_defaults(func=cmd_ctx_get)
    p_cg_ls = cg_sub.add_parser("list")
    p_cg_ls.add_argument("--limit", type=int, default=20)
    p_cg_ls.set_defaults(func=cmd_ctx_list)

    p_dir = sub.add_parser("direction")
    dir_sub = p_dir.add_subparsers(dest="direction_command", required=True)
    p_dir_lock = dir_sub.add_parser("lock")
    p_dir_lock.add_argument("run_id")
    p_dir_lock.add_argument("direction")
    p_dir_lock.add_argument("--project-scope", default=None)
    p_dir_lock.add_argument("--project-dir", default=None)
    p_dir_lock.add_argument("--force", action="store_true")
    p_dir_lock.set_defaults(func=cmd_direction_lock)
    p_dir_show = dir_sub.add_parser("show")
    p_dir_show.add_argument("run_id")
    p_dir_show.set_defaults(func=cmd_direction_show)

    p_ver = sub.add_parser("verifier")
    ver_sub = p_ver.add_subparsers(dest="verifier_command", required=True)
    p_vg = ver_sub.add_parser("gate")
    p_vg.add_argument("target")
    p_vg.add_argument("--test-cmd", default=None)
    p_vg.add_argument("--require-files", default=None)
    p_vg.add_argument("--run", default=None)
    p_vg.add_argument("--require-tests", action="store_true")
    p_vg.add_argument("--media", action="store_true")
    p_vg.set_defaults(func=cmd_verifier_gate)
    p_vc = ver_sub.add_parser("checkpoint")
    p_vc.add_argument("target")
    p_vc.add_argument("--run", required=True)
    p_vc.add_argument("--test-cmd", default=None)
    p_vc.add_argument("--require-files", default=None)
    p_vc.add_argument("--require-tests", action="store_true")
    p_vc.add_argument("--media", action="store_true")
    p_vc.add_argument("--no-auto-restore", action="store_true")
    p_vc.set_defaults(func=cmd_verifier_checkpoint)

    p_pipe = sub.add_parser("pipeline")
    pipe_sub = p_pipe.add_subparsers(dest="pipeline_command", required=True)
    p_pi = pipe_sub.add_parser("init")
    p_pi.add_argument("--task", required=True)
    p_pi.add_argument("--project-dir", default=None)
    p_pi.add_argument("--direction", default=None)
    p_pi.add_argument("--run", default=None)
    p_pi.set_defaults(func=cmd_pipeline_init)
    p_ps = pipe_sub.add_parser("status")
    p_ps.add_argument("run_id")
    p_ps.set_defaults(func=cmd_pipeline_status)
    p_pa_p = pipe_sub.add_parser("advance")
    p_pa_p.add_argument("run_id")
    p_pa_p.add_argument("--stage", required=True)
    p_pa_p.add_argument("--artifact", default=None)
    p_pa_p.add_argument("--note", default="")
    p_pa_p.add_argument("--run-verify", action="store_true")
    p_pa_p.add_argument("--test-cmd", default=None)
    p_pa_p.add_argument("--force", action="store_true")
    p_pa_p.set_defaults(func=cmd_pipeline_advance)

    p_dom = sub.add_parser("domain")
    dom_sub = p_dom.add_subparsers(dest="domain_command", required=True)
    p_dom_c = dom_sub.add_parser("classify")
    p_dom_c.add_argument("task")
    p_dom_c.add_argument("--project-dir", default=None)
    p_dom_c.set_defaults(func=cmd_domain_classify)

    p_contract = sub.add_parser("contract")
    contract_sub = p_contract.add_subparsers(dest="contract_command", required=True)
    p_c_status = contract_sub.add_parser("status")
    p_c_status.add_argument("run_id")
    p_c_status.set_defaults(func=cmd_contract_status)
    p_c_gate = contract_sub.add_parser("gate")
    p_c_gate.add_argument("run_id")
    p_c_gate.add_argument("--exclude-reflect", action="store_true")
    p_c_gate.set_defaults(func=cmd_contract_gate)
    p_c_select = contract_sub.add_parser("select-skills")
    p_c_select.add_argument("run_id")
    p_c_select.add_argument("json_payload")
    p_c_select.set_defaults(func=cmd_contract_select_skills)
    p_c_advance = contract_sub.add_parser("advance")
    p_c_advance.add_argument("run_id")
    p_c_advance.add_argument("requirement_id")
    p_c_advance.add_argument("status")
    p_c_advance.add_argument("json_payload")
    p_c_advance.set_defaults(func=cmd_contract_advance)

    p_usage = sub.add_parser("usage")
    usage_sub = p_usage.add_subparsers(dest="usage_command", required=True)
    p_u_stats = usage_sub.add_parser("stats")
    p_u_stats.set_defaults(func=cmd_usage_stats)

    parsed = parser.parse_args(argv)
    from . import usage_log as _usage_mod
    _feature = parsed.command
    for _attr in ("skill_command", "memory_command", "autopilot_command",
                  "github_command", "orch_command", "pipeline_command",
                  "domain_command", "learn_command", "usage_command",
                  "handoff_command", "verifier_command", "contract_command",
                  "repomap_command", "reflect_command", "patch_command",
                  "shadow_command", "ctx_command", "direction_command"):
        _sub = getattr(parsed, _attr, None)
        if _sub:
            _feature = f"{parsed.command}.{_sub}"
            break
    _rc = parsed.func(parsed)
    _run_id = getattr(parsed, "run_id", None) or getattr(parsed, "run", None) or getattr(parsed, "from_run", None)
    _usage_mod.log_feature(_feature, run_id=_run_id or None, rc=_rc)
    return _rc


if __name__ == "__main__":
    sys.exit(main())
