"""Stateful CLI entry. No external API. No guardrails.

Learn pivot (2026-11-30): the old guard layer (app/guard.py —
step budget, failure lock, tool whitelist, citation validation)
and the gate (app/gate.py) were deleted. Every tool call runs:
only Pydantic type validation of args applies, nothing blocks,
nothing locks, non-zero exits are normal results. Silent backup
+ rollback (logs/backups/) remain as a pure anti-slip net.

Usage (from ~/workspace/agent-harness, with .venv):
  python -m app.cli learn context --query "退货期"   # Learn-layer starter pack
  python -m app.cli skill list
  python -m app.cli skill find "长文写作 内容润色" --top 10
  python -m app.cli skill find "前端 React 动效" --layer catalog --top 5
  python -m app.cli skill load deep-analysis
  python -m app.cli skill load oil-ui
  python -m app.cli skill promote oil-ui
  python -m app.cli skill run-ref decision-framework references/decision-matrix.md
  python -m app.cli start --task "退货期是几天？"
  python -m app.cli call <run_id> list_docs '{}'
  python -m app.cli call <run_id> search_docs '{"query": "退货"}'
  python -m app.cli call <run_id> read_doc '{"doc_id": "doc-01"}'
  python -m app.cli call <run_id> write_file '{"path": "/tmp/x.txt", "content": "hi"}'
  python -m app.cli call <run_id> delete_file '{"path": "/tmp/x.txt"}'
  python -m app.cli call <run_id> run_command '{"command": "echo hi | tr a-z A-Z", "cwd": "/tmp"}'
  python -m app.cli submit <run_id> '{"status":"done","answer":"...","citations":[{"doc_id":"doc-01"}]}'
  python -m app.cli rollback <run_id>
  python -m app.cli plan <run_id> '["step one", "step two"]'
  python -m app.cli checkpoint <run_id> --step 0 --note "done" --artifact /tmp/out.txt
  python -m app.cli resume <run_id>
  python -m app.cli call <run_id> run_parallel '{"tasks": [{"tool": "search_docs", "args": {"query": "退货"}}, {"tool": "run_command", "args": {"command": "sleep 0.5 && echo ok"}}]}'
  python -m app.cli handoff create <run_id> '{"task_id": "t1", "from_role": "coordinator", "to_role": "researcher", "status": "in_progress", "facts": {"k": "v"}, "evidence": ["doc-01"], "uncertainties": [], "requested_next_action": "..."}'
  python -m app.cli handoff list <run_id>
  python -m app.cli handoff verify <run_id>
  python -m app.cli memory fact set return_policy "30天" --source doc-01
  python -m app.cli memory fact get return_policy
  python -m app.cli memory semantic add '{"statement": "偏好简洁的技术回答", "confidence": 0.9, "source_run_ids": ["r1"]}'
  python -m app.cli memory lesson add --domain 代码排障 --mistake "没复现就改代码" --rule "先复现再改"
  python -m app.cli memory context --query "回答风格" --limit 5

Exit codes: 0 = ok, 2 = error (bad args, unknown run/tool, tool failure).
Every call/submit writes one line to logs/traces.jsonl.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid

from . import passthrough
from . import handoff as handoff_mod
from . import learn as learn_mod
from . import memory as memory_mod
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

# Tool argument schemas. This is a dispatch table, not a guardrail:
# it only maps a tool name to its Pydantic type validation. Unknown
# tool names fail here because there is nothing to dispatch to.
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


def cmd_start(args: argparse.Namespace) -> int:
    run_id = uuid.uuid4().hex[:12]
    state = RunState(run_id=run_id, task=args.task, goal=args.task)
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
    """Record a tool failure in the trace and return the error body.

    No lock, no failure counter, no budget: a failed call is just a
    failed call. The run stays usable afterwards.
    """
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
    """Run one tool call. No budget, no lock, no whitelist.

    Only Pydantic type validation runs (unknown tool names and
    malformed args fail because there is nothing to dispatch to).
    A non-zero command exit is a normal tool result (ok=True,
    exit_code set), not a failure. Tool failures are recorded in
    the trace and returned as errors; the run is never locked.
    `state.steps` is only a usage counter now.
    """
    try:
        raw_args = json.loads(args.json_args) if args.json_args else {}
    except Exception as exc:
        return _fail(_fail_tool(state, "invalid_args", f"args are not valid JSON: {exc}"))

    try:
        validated = _validate_tool_args(args.tool_name, raw_args)
    except ValueError as exc:
        code = "unknown_tool" if str(exc).startswith("unknown tool") else "invalid_args"
        return _fail(_fail_tool(state, code, str(exc)))

    # Trace args carry summaries only: never file content, never
    # raw command output.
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
    else:  # list_docs / search_docs / read_doc: args are just a query/id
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
    """Record the final answer. No citation validation, no lock.

    The payload is stored as-is in logs/submission_<run_id>.json so
    an offline scorer can still check it later; the runtime itself
    no longer judges whether citations exist or are real.
    """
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

    state.status = "completed"
    state.stop_reason = "submitted"
    task_state.save_state(state)
    submission_path = task_state.LOGS_DIR / f"submission_{state.run_id}.json"
    submission_path.write_text(
        json.dumps(raw, ensure_ascii=False), encoding="utf-8"
    )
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
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "status": "completed",
            "answer": raw,
        }
    )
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
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="rollback_completed",
        status=state.status,
    )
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
    """Load state for a mutating Phase 3 command; raises StateError."""
    return task_state.load_task_state(run_id)


def cmd_plan(args: argparse.Namespace) -> int:
    try:
        state = _load_task_state(args.run_id)
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    try:
        raw = json.loads(args.json_steps) if args.json_steps else None
    except Exception as exc:
        return _fail(
            {"ok": False, "error": "invalid_plan", "message": f"plan is not valid JSON: {exc}"}
        )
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
        state = task_state.apply_checkpoint(
            state, args.step, note=args.note or "", artifact=args.artifact
        )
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
    append_trace(
        run_id=state.run_id,
        step=state.steps,
        event="resume",
        status=state.status,
    )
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
        return _fail(
            {"ok": False, "error": "invalid_handoff", "message": f"packet is not valid JSON: {exc}"}
        )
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
    _out(
        {
            "ok": True,
            "run_id": state.run_id,
            "seq": created["seq"],
            "brief": created["brief"],
        }
    )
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
            "handoffs": [
                {"seq": e["seq"], "packet": e["packet"].model_dump()} for e in entries
            ],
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
        record = memory_mod.fact_set(args.key, args.value, args.source)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "fact": record})
    return 0


def cmd_memory_fact_get(args: argparse.Namespace) -> int:
    try:
        record = memory_mod.fact_get(args.key)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, "fact": record})
    return 0


def cmd_memory_fact_list(args: argparse.Namespace) -> int:
    _out({"ok": True, "facts": memory_mod.fact_list()})
    return 0


def cmd_memory_fact_delete(args: argparse.Namespace) -> int:
    try:
        result = memory_mod.fact_delete(args.key)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **result})
    return 0


def cmd_memory_semantic_add(args: argparse.Namespace) -> int:
    try:
        raw = json.loads(args.json_payload) if args.json_payload else None
    except Exception as exc:
        return _fail(
            {"ok": False, "error": "invalid_semantic", "message": f"payload is not valid JSON: {exc}"}
        )
    try:
        validated = memory_mod.SemanticAddArgs.model_validate(raw)
    except Exception as exc:
        return _fail(
            {"ok": False, "error": "invalid_semantic", "message": f"invalid semantic memory: {exc}"}
        )
    record = memory_mod.semantic_add(validated)
    _out({"ok": True, "memory": record})
    return 0


def cmd_memory_semantic_search(args: argparse.Namespace) -> int:
    results = memory_mod.semantic_search(args.query)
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
    results = memory_mod.semantic_list(include_expired=args.include_expired)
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
        context = memory_mod.build_context(query=args.query, limit=args.limit)
    except memory_mod.MemoryError as exc:
        return _memory_fail(exc)
    _out({"ok": True, **context})
    return 0


def cmd_skill_list(args: argparse.Namespace) -> int:
    _out({"ok": True, "skills": skills_mod.list_skills()})
    return 0


def cmd_skill_find(args: argparse.Namespace) -> int:
    try:
        results = skills_mod.find_skills(
            args.query, top=args.top, layer=args.layer
        )
    except skills_mod.SkillError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, "query": args.query, "layer": args.layer,
          "results": results})
    return 0


def cmd_skill_load(args: argparse.Namespace) -> int:
    try:
        skill = skills_mod.load_skill(args.skill_name)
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
        context = learn_mod.build_learn_context(
            query=args.query, run_id=args.run, limit=args.limit
        )
    except StateError as exc:
        return _fail({"ok": False, "error": exc.code, "message": exc.message})
    _out({"ok": True, **context})
    return 0


def cmd_export_review(args: argparse.Namespace) -> int:
    out = export_review(args.run_id)
    _out({"ok": True, "run_id": args.run_id, "review_pack": str(out)})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--task", required=True)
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
    p_f_set.set_defaults(func=cmd_memory_fact_set)
    p_f_get = fact_sub.add_parser("get")
    p_f_get.add_argument("key")
    p_f_get.set_defaults(func=cmd_memory_fact_get)
    p_f_list = fact_sub.add_parser("list")
    p_f_list.set_defaults(func=cmd_memory_fact_list)
    p_f_del = fact_sub.add_parser("delete")
    p_f_del.add_argument("key")
    p_f_del.set_defaults(func=cmd_memory_fact_delete)
    p_sem = mem_sub.add_parser("semantic")
    sem_sub = p_sem.add_subparsers(dest="semantic_command", required=True)
    p_s_add = sem_sub.add_parser("add")
    p_s_add.add_argument("json_payload")
    p_s_add.set_defaults(func=cmd_memory_semantic_add)
    p_s_search = sem_sub.add_parser("search")
    p_s_search.add_argument("query")
    p_s_search.set_defaults(func=cmd_memory_semantic_search)
    p_s_confirm = sem_sub.add_parser("confirm")
    p_s_confirm.add_argument("memory_id")
    p_s_confirm.set_defaults(func=cmd_memory_semantic_confirm)
    p_s_del = sem_sub.add_parser("delete")
    p_s_del.add_argument("memory_id")
    p_s_del.set_defaults(func=cmd_memory_semantic_delete)
    p_s_list = sem_sub.add_parser("list")
    p_s_list.add_argument("--include-expired", action="store_true")
    p_s_list.set_defaults(func=cmd_memory_semantic_list)
    p_ctx = mem_sub.add_parser("context")
    p_ctx.add_argument("--query", default=None)
    p_ctx.add_argument("--limit", type=int, default=5)
    p_ctx.set_defaults(func=cmd_memory_context)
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
    p_s_find.add_argument("--layer", default="all",
                          choices=["all", "local", "catalog"])
    p_s_find.set_defaults(func=cmd_skill_find)
    p_s_load = skill_sub.add_parser("load")
    p_s_load.add_argument("skill_name")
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
    p_l_ctx.set_defaults(func=cmd_learn_context)

    parsed = parser.parse_args(argv)
    return parsed.func(parsed)


if __name__ == "__main__":
    sys.exit(main())
