"""v10.1 tests: Universal Domain-Agnostic DAG, Auto-Rollback Checkpoint, Media Check, Delivery Reflection."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args: str, env_override: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def test_v10_1_universal_dag_fanout_diamond_stage_gate():
    """Universal DAG supports ANY domain via fanout, diamond, and stage-gate topologies with wave calculation."""
    # 1. fanout (e.g. 4 batch items)
    p1 = run_cli(
        "orch", "pattern", "u-fanout-1",
        "--kind", "fanout",
        "--goal", "Produce 4 short explainers",
        "--items", "Clip 1,Clip 2,Clip 3,Clip 4",
        "--paths", "out/c1,out/c2,out/c3,out/c4",
    )
    assert p1.returncode == 0, p1.stderr
    o1 = json.loads(p1.stdout)
    assert o1["wave_count"] == 3
    assert o1["waves"][1]["parallel"] is True
    assert len(o1["waves"][1]["nodes"]) == 4

    # 2. diamond (multi-track engineering or research)
    p2 = run_cli(
        "orch", "pattern", "u-diamond-1",
        "--kind", "diamond",
        "--goal", "Build interactive workbench",
        "--items", "3D Scene,UI Controls,Local Storage",
        "--paths", "src/scene,src/ui,src/storage",
    )
    assert p2.returncode == 0, p2.stderr
    o2 = json.loads(p2.stdout)
    assert o2["wave_count"] == 4  # spec -> [3 tracks] -> integrate -> verify_join
    assert len(o2["waves"][1]["nodes"]) == 3

    # 3. stage-gate (strict sequential)
    p3 = run_cli(
        "orch", "pattern", "u-seq-1",
        "--kind", "stage-gate",
        "--goal", "Data ETL pipeline",
        "--items", "Collect,Clean,Analyze,Report",
    )
    assert p3.returncode == 0, p3.stderr
    o3 = json.loads(p3.stdout)
    assert o3["wave_count"] == 4
    assert all(not w["parallel"] for w in o3["waves"])

    # 4. orch waves query works on any initialized DAG
    pw = run_cli("orch", "waves", "u-diamond-1")
    assert pw.returncode == 0
    assert json.loads(pw.stdout)["wave_count"] == 4


def test_v10_1_verifier_checkpoint_auto_rollback_on_regression(tmp_path: Path):
    """verifier checkpoint saves best shadow snapshot on pass, and auto-restores it if a later edit regresses."""
    proj = tmp_path / "auto_rb"
    proj.mkdir()
    (proj / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests/test_calc.py").write_text("from calc import mul\ndef test_mul():\n    assert mul(3, 4) == 12\n", encoding="utf-8")

    # 1. Passing run -> saves best shadow snapshot
    p1 = run_cli("verifier", "checkpoint", str(proj), "--run", "v101-rb-test")
    assert p1.returncode == 0, p1.stdout + p1.stderr
    o1 = json.loads(p1.stdout)
    assert o1["checkpoint_action"] == "snapshot_saved"

    # 2. Break calc.py -> regression detected & auto-restored back to working code!
    (proj / "calc.py").write_text("def mul(a, b):\n    return a + b\n", encoding="utf-8")
    p2 = run_cli("verifier", "checkpoint", str(proj), "--run", "v101-rb-test")
    assert p2.returncode == 2
    o2 = json.loads(p2.stdout)
    assert o2["regressed"] is True
    assert o2["checkpoint_action"].startswith("auto_restored:")
    assert "return a * b" in (proj / "calc.py").read_text(encoding="utf-8")


def test_v10_1_pipeline_deliver_auto_reflection_and_playbook(tmp_path: Path):
    """pipeline advance --stage deliver records verifier failure lessons and appends a playbook entry."""
    db_env = {"AGENT_MEMORY_DB": str(tmp_path / "mem.db")}
    proj = tmp_path / "pb_proj"
    proj.mkdir()
    (proj / "m.py").write_text("def f():\n    return 0\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests/test_m.py").write_text("from m import f\ndef test_f():\n    assert f() == 1\n", encoding="utf-8")

    p_init = run_cli("pipeline", "init", "--task", "Demo playbook", "--project-dir", str(proj), "--direction", "CLI", env_override=db_env)
    rid = json.loads(p_init.stdout)["run_id"]
    run_cli("pipeline", "advance", rid, "--stage", "benchmark", "--artifact", str(proj / "m.py"), env_override=db_env)
    run_cli("pipeline", "advance", rid, "--stage", "build", "--artifact", str(proj / "m.py"), env_override=db_env)
    # First verify fails
    assert run_cli("pipeline", "advance", rid, "--stage", "verify", "--run-verify", env_override=db_env).returncode != 0
    # Fix & verify passes
    (proj / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert run_cli("pipeline", "advance", rid, "--stage", "verify", "--run-verify", env_override=db_env).returncode == 0
    # Deliver triggers auto-reflection
    p_del = run_cli("pipeline", "advance", rid, "--stage", "deliver", env_override=db_env)
    assert p_del.returncode == 0
    del_obj = json.loads(p_del.stdout)
    assert del_obj["delivery_reflection"]["lessons_recorded"] == 1
    assert del_obj["delivery_reflection"]["playbook_saved"] is True
