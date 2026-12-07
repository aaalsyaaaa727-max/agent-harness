"""Phase 1 CLI harness tests — real subprocess runs.

Learn pivot (2026-11-30): the guard layer is gone — no step
budget, no failure lock, no whitelist, no citation validation.
These tests now assert the absence of blocking: failures are just
failures, the run stays usable, and submit accepts any payload.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
TRACE = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "traces.jsonl"


def run_cli(*argv: str):
    python = str(PY) if PY.exists() else sys.executable
    return subprocess.run(
        [python, "-m", "app.cli", *argv],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


def out_json(proc) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


def start_run(task: str = "退货期是几天？") -> str:
    proc = run_cli("start", "--simple", "--task", task)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["run_id"]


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


def test_01_normal_flow_with_citations():
    run_id = start_run()
    p = run_cli("call", run_id, "list_docs", "{}")
    assert p.returncode == 0, p.stdout
    assert len(out_json(p)["result"]["docs"]) == 6

    p = run_cli("call", run_id, "search_docs", '{"query": "退货", "max_results": 5}')
    assert p.returncode == 0, p.stdout
    assert any(r["doc_id"] == "doc-01" for r in out_json(p)["result"]["results"])

    p = run_cli("call", run_id, "read_doc", '{"doc_id": "doc-01"}')
    assert p.returncode == 0, p.stdout
    assert "30 天" in out_json(p)["result"]["content"]

    payload = json.dumps(
        {
            "status": "done",
            "answer": "退货期自签收起 30 天。",
            "citations": [{"doc_id": "doc-01"}],
        },
        ensure_ascii=False,
    )
    p = run_cli("submit", run_id, payload)
    assert p.returncode == 0, p.stdout
    assert out_json(p)["status"] == "completed"

    events = trace_events(run_id)
    kinds = [e["event"] for e in events]
    assert kinds[0] == "run_started"
    assert "tool_completed" in kinds
    assert kinds[-1] == "run_completed"
    assert all("run_id" in e and "trace_id" in e and "latency_ms" in e or e["event"] == "run_started" for e in events)


def test_02_read_doc_blocks_path_traversal():
    run_id = start_run()
    for evil in ["../doc-01", "../../etc/passwd", "doc-01/../../secret", "..%2Fdoc-01"]:
        p = run_cli("call", run_id, "read_doc", json.dumps({"doc_id": evil}))
        assert p.returncode != 0, f"traversal not blocked: {evil} -> {p.stdout}"
        assert out_json(p)["ok"] is False
    # No lock any more: four consecutive rejections leave the run
    # usable, and a normal call still succeeds.
    p = run_cli("call", run_id, "list_docs", "{}")
    assert p.returncode == 0, p.stdout
    events = trace_events(run_id)
    assert any(e["event"] == "tool_failed" for e in events)
    assert not any(e.get("status") == "blocked" for e in events)


def test_03_unknown_tool_and_illegal_args_rejected():
    run_id = start_run()
    p = run_cli("call", run_id, "delete_doc", "{}")
    assert p.returncode != 0
    assert out_json(p)["error"] == "unknown_tool"

    p = run_cli(
        "call", run_id, "search_docs", '{"query": "退货", "max_results": 999}'
    )
    assert p.returncode != 0
    assert out_json(p)["error"] == "invalid_args"

    p = run_cli("call", run_id, "search_docs", '{"query": "退货", "evil": 1}')
    assert p.returncode != 0  # extra="forbid"
    assert out_json(p)["error"] == "invalid_args"

    # Failures never lock: the same run still takes a good call.
    p = run_cli("call", run_id, "list_docs", "{}")
    assert p.returncode == 0, p.stdout


def test_04_no_lock_after_consecutive_failures():
    run_id = start_run()
    p1 = run_cli("call", run_id, "no_such_tool", "{}")
    assert p1.returncode != 0
    assert out_json(p1)["status"] == "active"

    p2 = run_cli("call", run_id, "also_bad", "{}")
    assert p2.returncode != 0
    assert out_json(p2)["status"] == "active"
    assert "locked" not in out_json(p2)

    # Subsequent calls — including a valid one and submit — work.
    p3 = run_cli("call", run_id, "list_docs", "{}")
    assert p3.returncode == 0, p3.stdout

    p4 = run_cli(
        "submit",
        run_id,
        json.dumps({"status": "done", "answer": "x", "citations": [{"doc_id": "doc-01"}]}),
    )
    assert p4.returncode == 0, p4.stdout
    assert out_json(p4)["status"] == "completed"


def test_05_no_step_budget():
    run_id = start_run()
    for _ in range(10):
        p = run_cli("call", run_id, "list_docs", "{}")
        assert p.returncode == 0, p.stdout

    events = trace_events(run_id)
    completed = [e for e in events if e["event"] == "tool_completed"]
    assert len(completed) == 10
    assert not any(e["event"] == "budget_exceeded" for e in events)
    assert not any(e.get("status") == "blocked" for e in events)
