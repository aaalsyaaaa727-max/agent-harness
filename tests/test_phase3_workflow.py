"""Phase 3 workflow tests — real subprocess runs, no mocks.

1. start -> plan -> checkpoint -> resume, with persistence proven
   by re-reading state in a fresh process (every CLI call is its
   own process, so `resume` in a later call IS the restart case).
2. run_parallel runs 3 x 0.5s commands concurrently: the parallel
   elapsed time must be < 1.2s (serial would be 1.5s+).
3. Parallel subtask results are fully recorded in traces.jsonl.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
TRACE = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "traces.jsonl"
AUDIT = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "audit.jsonl"


def run_cli(*argv: str):
    python = str(PY) if PY.exists() else sys.executable
    return subprocess.run(
        [python, "-m", "app.cli", *argv],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )


def out_json(proc) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


def start_run(task: str) -> str:
    proc = run_cli("start", "--simple", "--task", task)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["run_id"]


def state_of(run_id: str) -> dict:
    return json.loads((Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / f"state_{run_id}.json").read_text(encoding="utf-8"))


def trace_events(run_id: str) -> list[dict]:
    trace = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "traces.jsonl"
    if not trace.exists():
        return []
    events = []
    for line in trace.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("run_id") == run_id:
            events.append(rec)
    return events


def audit_events(run_id: str) -> list[dict]:
    audit = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "audit.jsonl"
    if not audit.exists():
        return []
    events = []
    for line in audit.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("run_id") == run_id:
            events.append(rec)
    return events


def test_01_plan_checkpoint_resume_survives_restart(tmp_path: Path):
    artifact = tmp_path / "out.txt"
    artifact.write_text("step zero output", encoding="utf-8")

    run_id = start_run("整理三篇文档并汇总")
    steps = ["检索退货政策", "检索运费规则", "汇总成表"]
    proc = run_cli("plan", run_id, json.dumps(steps, ensure_ascii=False))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_json(proc)["plan_steps"] == steps

    proc = run_cli(
        "checkpoint",
        run_id,
        "--step",
        "0",
        "--note",
        "已读 doc-01",
        "--artifact",
        str(artifact),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_json(proc)["completed_steps"] == [0]

    proc = run_cli(
        "checkpoint", run_id, "--step", "1", "--note", "已读 doc-02"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_json(proc)["completed_steps"] == [0, 1]

    # Simulate a process restart: resume runs in a brand-new process
    # and must read the persisted progress back exactly.
    proc = run_cli("resume", run_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ctx = out_json(proc)
    assert ctx["goal"] == "整理三篇文档并汇总"
    assert ctx["completed_steps"] == [0, 1]
    assert [r["index"] for r in ctx["remaining_steps"]] == [2]
    assert ctx["remaining_steps"][0]["step"] == "汇总成表"
    assert ctx["artifacts"] == {"0": str(artifact)}
    assert any("已读 doc-01" in n for n in ctx["notes"])
    assert "汇总成表" in ctx["next_action"]
    assert "整理三篇文档并汇总" in ctx["context_text"]

    # The state file on disk agrees with the resume output.
    saved = state_of(run_id)
    assert saved["plan_steps"] == steps
    assert saved["completed_steps"] == [0, 1]
    assert saved["artifacts"] == {"0": str(artifact)}

    # Resume a second time: same answer, no state drift.
    proc = run_cli("resume", run_id)
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["completed_steps"] == [0, 1]


def test_02_run_parallel_is_faster_than_serial(tmp_path: Path):
    run_id = start_run("并行测速")
    tasks = [
        {"tool": "run_command", "args": {"command": "sleep 0.5 && echo task-A", "cwd": str(tmp_path)}},
        {"tool": "run_command", "args": {"command": "sleep 0.5 && echo task-B", "cwd": str(tmp_path)}},
        {"tool": "run_command", "args": {"command": "sleep 0.5 && echo task-C", "cwd": str(tmp_path)}},
    ]
    started = time.perf_counter()
    proc = run_cli("call", run_id, "run_parallel", json.dumps({"tasks": tasks}))
    wall_ms = (time.perf_counter() - started) * 1000
    assert proc.returncode == 0, proc.stdout + proc.stderr
    body = out_json(proc)
    assert body["ok"] is True
    result = body["result"]
    assert result["count"] == 3
    # Parallel elapsed time (inside the tool) beats serial 1.5s.
    assert result["elapsed_ms"] < 1200, result["elapsed_ms"]
    # Results come back in input order, all present.
    outs = [r["result"]["stdout"].strip() for r in result["results"]]
    assert outs == ["task-A", "task-B", "task-C"]
    assert all(r["ok"] is True for r in result["results"])
    assert all(r["result"]["exit_code"] == 0 for r in result["results"])
    # Wall clock for the whole CLI call is also well under serial
    # 1.5s + interpreter startup; 1.2s of that is the parallel work.
    assert wall_ms < 2500, wall_ms


def test_03_parallel_results_written_to_trace_and_audit(tmp_path: Path):
    run_id = start_run("并行留痕")
    tasks = [
        {"tool": "search_docs", "args": {"query": "退货", "max_results": 5}},
        {"tool": "read_doc", "args": {"doc_id": "doc-02"}},
        {"tool": "run_command", "args": {"command": "echo hi", "cwd": str(tmp_path)}},
    ]
    proc = run_cli("call", run_id, "run_parallel", json.dumps({"tasks": tasks}))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    body = out_json(proc)
    assert body["ok"] is True
    assert [r["tool"] for r in body["result"]["results"]] == [
        "search_docs",
        "read_doc",
        "run_command",
    ]
    assert all(r["ok"] is True for r in body["result"]["results"])

    events = trace_events(run_id)
    completed = [e for e in events if e["event"] == "tool_completed"]
    # One outer run_parallel line + one line per subtask.
    assert any(e.get("tool_name") == "run_parallel" for e in completed)
    subtask_tools = {e.get("tool_name") for e in completed}
    assert {"search_docs", "read_doc", "run_command"} <= subtask_tools
    # Subtask trace ids are unique (suffix p0/p1/p2), none collide.
    trace_ids = [e["trace_id"] for e in events]
    assert len(trace_ids) == len(set(trace_ids))

    audits = audit_events(run_id)
    parallel_audits = [a for a in audits if a["event"] == "run_parallel_subtask"]
    assert len(parallel_audits) == 3
    # append_audit merges `extra` into the record top level.
    assert {a["tool"] for a in parallel_audits} == {
        "search_docs",
        "read_doc",
        "run_command",
    }
