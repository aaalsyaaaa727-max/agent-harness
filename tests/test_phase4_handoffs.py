"""Phase 4 handoff tests — real subprocess runs, no mocks.

1. coordinator -> researcher -> executor chain persists, with
   trace + audit records and a clean launch brief (no chat history).
2. The contract hard-rejects an unknown role, a self-handoff,
   and a packet missing a required field.
3. Anti-ping-pong: the 7th handoff on one run_id is refused.
4. `handoff verify` passes a chain that carries facts through
   and fails a chain that drops a fact mid-way.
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
AUDIT = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "audit.jsonl"
HANDOFFS = Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / "handoffs"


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


def start_run(task: str = "核对退货期并汇总") -> str:
    proc = run_cli("start", "--simple", "--task", task)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["run_id"]


def packet(*, task_id="t1", frm="coordinator", to="researcher", facts, status="in_progress"):
    return {
        "task_id": task_id,
        "from_role": frm,
        "to_role": to,
        "status": status,
        "facts": facts,
        "evidence": ["doc-01", "doc-06"],
        "uncertainties": ["以哪份为准尚未决定"],
        "requested_next_action": "核验退货期事实并回传",
    }


def create(run_id: str, pkt: dict):
    return run_cli("handoff", "create", run_id, json.dumps(pkt, ensure_ascii=False))


def events_for(run_id: str, path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("run_id") == run_id:
            rows.append(rec)
    return rows


FACTS = {"return_period_doc01": "30天", "return_period_doc06": "15天"}


def test_01_normal_chain_persists_with_brief_and_records():
    run_id = start_run()
    p1 = create(run_id, packet(frm="coordinator", to="researcher", facts=dict(FACTS)))
    assert p1.returncode == 0, p1.stdout + p1.stderr
    b1 = out_json(p1)
    assert b1["ok"] is True and b1["seq"] == 1
    brief = b1["brief"]
    assert brief["to_role"] == "researcher"
    assert brief["role_instruction"]["allowed_tools"] == [
        "list_docs",
        "search_docs",
        "read_doc",
        "run_parallel",
    ]
    assert brief["packet"]["facts"] == FACTS
    # The brief is role instruction + structured packet only: no chat
    # history, no free-form summary, no extra keys smuggling context.
    assert set(brief.keys()) == {
        "brief_version",
        "run_id",
        "handoff_seq",
        "task_id",
        "to_role",
        "role_instruction",
        "packet",
    }
    assert "history" not in brief and "transcript" not in json.dumps(brief)

    p2 = create(
        run_id,
        packet(
            task_id="t2",
            frm="researcher",
            to="executor",
            facts=dict(FACTS),
            status="completed",
        ),
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert out_json(p2)["seq"] == 2

    assert (Path(os.environ["AGENT_LOGS_DIR"]) / "handoffs" / f"{run_id}_1.json").is_file()
    assert (Path(os.environ["AGENT_LOGS_DIR"]) / "handoffs" / f"{run_id}_2.json").is_file()

    proc = run_cli("handoff", "list", run_id)
    assert proc.returncode == 0, proc.stdout
    listed = out_json(proc)
    assert listed["count"] == 2
    assert [h["seq"] for h in listed["handoffs"]] == [1, 2]
    assert listed["handoffs"][0]["packet"]["from_role"] == "coordinator"

    traces = events_for(run_id, Path(os.environ["AGENT_LOGS_DIR"]) / "traces.jsonl")
    assert len([e for e in traces if e["event"] == "handoff_created"]) == 2
    audits = events_for(run_id, Path(os.environ["AGENT_LOGS_DIR"]) / "audit.jsonl")
    assert len([a for a in audits if a["event"] == "handoff_created"]) == 2


def test_02_contract_rejects_bad_role_self_handoff_missing_field():
    run_id = start_run()

    bad_role = packet(frm="coordinator", to="superuser", facts=dict(FACTS))
    proc = create(run_id, bad_role)
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "invalid_handoff"

    self_handoff = packet(frm="researcher", to="researcher", facts=dict(FACTS))
    proc = create(run_id, self_handoff)
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "invalid_handoff"

    missing_field = packet(frm="coordinator", to="researcher", facts=dict(FACTS))
    del missing_field["evidence"]
    proc = create(run_id, missing_field)
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "invalid_handoff"

    missing_facts = packet(frm="coordinator", to="researcher", facts=dict(FACTS))
    del missing_facts["facts"]
    proc = create(run_id, missing_facts)
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "invalid_handoff"

    # Nothing was persisted by the rejections.
    proc = run_cli("handoff", "list", run_id)
    assert out_json(proc)["count"] == 0


def test_03_six_handoffs_ok_seventh_refused():
    run_id = start_run()
    chain = [
        ("coordinator", "researcher"),
        ("researcher", "coordinator"),
        ("coordinator", "researcher"),
        ("researcher", "coordinator"),
        ("coordinator", "researcher"),
        ("researcher", "coordinator"),
    ]
    for i, (frm, to) in enumerate(chain, start=1):
        proc = create(
            run_id,
            packet(task_id=f"t{i}", frm=frm, to=to, facts=dict(FACTS)),
        )
        assert proc.returncode == 0, f"handoff {i}: {proc.stdout + proc.stderr}"
        assert out_json(proc)["seq"] == i

    proc = create(
        run_id,
        packet(task_id="t7", frm="coordinator", to="researcher", facts=dict(FACTS)),
    )
    assert proc.returncode != 0
    body = out_json(proc)
    assert body["error"] == "handoff_budget_exceeded"
    assert "max_handoffs=6" in body["message"]

    proc = run_cli("handoff", "list", run_id)
    assert out_json(proc)["count"] == 6


def test_04_verify_passes_full_facts_and_fails_dropped_fact():
    # PASS: facts travel coordinator -> researcher -> executor intact.
    run_ok = start_run()
    assert create(run_ok, packet(frm="coordinator", to="researcher", facts=dict(FACTS))).returncode == 0
    assert create(
        run_ok,
        packet(task_id="t2", frm="researcher", to="executor", facts=dict(FACTS), status="completed"),
    ).returncode == 0
    proc = run_cli("handoff", "verify", run_ok)
    assert proc.returncode == 0, proc.stdout
    verdict = out_json(proc)
    assert verdict["pass"] is True
    assert verdict["checks"]["facts_preserved_step_by_step"] is True
    assert verdict["checks"]["roles_valid"] is True

    # FAIL: the researcher drops one fact before handing to executor.
    run_bad = start_run()
    assert create(run_bad, packet(frm="coordinator", to="researcher", facts=dict(FACTS))).returncode == 0
    dropped = {"return_period_doc01": "30天"}
    assert create(
        run_bad,
        packet(task_id="t2", frm="researcher", to="executor", facts=dropped, status="completed"),
    ).returncode == 0
    proc = run_cli("handoff", "verify", run_bad)
    assert proc.returncode != 0
    verdict = out_json(proc)
    assert verdict["pass"] is False
    assert verdict["checks"]["facts_preserved_step_by_step"] is False
    assert any("return_period_doc06" in f for f in verdict["failures"])
