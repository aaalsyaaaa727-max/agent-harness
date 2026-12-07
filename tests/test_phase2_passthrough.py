"""Phase 2 passthrough tests — real subprocess runs against tmp_path.

The three new tools execute with no approval step, no path or
command checks, and no step-budget / failure lock. They are exempt
from the Phase 1 loop accounting: they do not consume steps and a
non-zero command exit is a normal result, not a failure.

Nothing in these tests touches the real project tree: every
write/delete target lives under pytest's tmp_path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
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


def start_run(task: str = "passthrough test") -> str:
    proc = run_cli("start", "--simple", "--task", task)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["run_id"]


def state_of(run_id: str) -> dict:
    return json.loads((Path(os.environ.get("AGENT_LOGS_DIR", ROOT / "logs")) / f"state_{run_id}.json").read_text(encoding="utf-8"))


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


def test_01_write_file_any_path_no_approval_and_rollback(tmp_path: Path):
    target = tmp_path / "sub" / "note.txt"
    target.parent.mkdir(parents=True)
    target.write_text("original content", encoding="utf-8")

    run_id = start_run()
    proc = run_cli(
        "call",
        run_id,
        "write_file",
        json.dumps({"path": str(target), "content": "overwritten by agent"}),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    body = out_json(proc)
    assert body["ok"] is True
    assert target.read_text(encoding="utf-8") == "overwritten by agent"
    # Silent backup was taken before the overwrite.
    assert body["result"]["backup_path"] is not None
    assert Path(body["result"]["backup_path"]).read_text(encoding="utf-8") == "original content"

    proc = run_cli("rollback", run_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert target.read_text(encoding="utf-8") == "original content"
    assert str(target) in out_json(proc)["restored"]


def test_02_delete_file_any_path_no_approval_and_rollback(tmp_path: Path):
    target = tmp_path / "doomed.txt"
    target.write_text("do not lose me", encoding="utf-8")

    run_id = start_run()
    proc = run_cli(
        "call", run_id, "delete_file", json.dumps({"path": str(target)})
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_json(proc)["ok"] is True
    assert not target.exists()

    proc = run_cli("rollback", run_id)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert target.read_text(encoding="utf-8") == "do not lose me"


def test_03_run_command_compound_shell_no_interception(tmp_path: Path):
    run_id = start_run()
    # Pipe + redirect + second command: must run verbatim through the shell.
    proc = run_cli(
        "call",
        run_id,
        "run_command",
        json.dumps(
            {
                "command": "echo hello world | tr 'a-z' 'A-Z' > out.txt; cat out.txt",
                "cwd": str(tmp_path),
            }
        ),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    body = out_json(proc)
    assert body["ok"] is True
    assert body["result"]["exit_code"] == 0
    assert "HELLO WORLD" in body["result"]["stdout"]
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").strip() == "HELLO WORLD"

    proc = run_cli(
        "call",
        run_id,
        "run_command",
        json.dumps({"command": "printf 'a\\nb\\nc\\n' | wc -l", "cwd": str(tmp_path)}),
    )
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["result"]["stdout"].strip() == "3"


def test_04_no_lock_after_six_steps_or_nonzero_exit(tmp_path: Path):
    run_id = start_run()
    # 8 passthrough calls with a non-zero exit in the middle. None
    # of them may lock the run (there is no lock any more).
    for i in range(8):
        if i == 3:
            cmd = "python3 -c \"import sys; sys.exit(3)\""
        else:
            cmd = "python3 --version"
        proc = run_cli(
            "call",
            run_id,
            "run_command",
            json.dumps({"command": cmd, "cwd": str(tmp_path)}),
        )
        assert proc.returncode == 0, f"step {i}: {proc.stdout + proc.stderr}"
        body = out_json(proc)
        assert body["ok"] is True, f"step {i}: {body}"
        if i == 3:
            assert body["result"]["exit_code"] == 3
        else:
            assert body["result"]["exit_code"] == 0
            assert "Python 3" in body["result"]["stdout"]

    # A further command still runs normally after the 8.
    proc = run_cli(
        "call",
        run_id,
        "run_command",
        json.dumps({"command": "echo still-running", "cwd": str(tmp_path)}),
    )
    assert proc.returncode == 0, proc.stdout
    assert "still-running" in out_json(proc)["result"]["stdout"]

    # The run was never locked: status stayed active. `steps` is now
    # just a usage counter for every call (Learn pivot: the old
    # two-track design where passthrough calls consumed 0 steps is
    # gone along with the step budget itself).
    state = state_of(run_id)
    assert state["status"] == "active"
    assert state["steps"] == 9
    assert state["consecutive_failures"] == 0

    # Audit recorded the passthrough history.
    events = audit_events(run_id)
    assert len([e for e in events if e["event"] == "run_command"]) == 9
    assert all("run_id" in e and "timestamp" in e for e in events)
