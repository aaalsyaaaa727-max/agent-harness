"""Intelligence-layer tests — real subprocess runs, no mocks.

1. Skill discovery vs activation: `skill list` returns only names
   + one-line triggers (no SKILL.md body leaks); `skill load`
   returns the full SKILL.md of the requested skill.
2. Lessons: `memory lesson add` is recalled by
   `memory context --query` (and not by an unrelated query).

(The gate test that used to be test_03 was removed in the
2026-11-30 Learn pivot: app/gate.py was deleted.)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"


def run_cli(*argv: str, env_extra: dict | None = None):
    python = str(PY) if PY.exists() else sys.executable
    env = {**os.environ, **(env_extra or {})}
    return subprocess.run(
        [python, "-m", "app.cli", *argv],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )


def out_json(proc) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_01_skill_list_hides_body_load_returns_full():
    proc = run_cli("skill", "list")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = out_json(proc)["skills"]
    names = [s["name"] for s in summary]
    assert names == ["code-master", "decision-framework", "deep-analysis",
                     "flagship-craft", "idea-to-ship", "ship-code", "ship-content"]
    assert all(s["trigger"] for s in summary)
    # Discovery must not leak the body: distinctive body phrases
    # from all six SKILL.md files are absent from the list output.
    assert "禁止盲猜" not in proc.stdout
    assert "反方视角" not in proc.stdout
    assert "最小验证脚本" not in proc.stdout
    assert "隐性代价" not in proc.stdout
    assert "吞料定案" not in proc.stdout
    assert "严禁只写片段" not in proc.stdout
    assert "去水润色" not in proc.stdout

    proc = run_cli("skill", "load", "code-master")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    skill = out_json(proc)["skill"]
    assert skill["name"] == "code-master"
    assert skill["trigger"] == "写代码、改代码、排查报错或定位 bug 时使用。"
    assert "禁止盲猜" in skill["content"]
    assert "最小验证脚本" in skill["content"]

    proc = run_cli("skill", "load", "deep-analysis")
    assert proc.returncode == 0, proc.stdout
    assert "反方视角" in out_json(proc)["skill"]["content"]

    proc = run_cli("skill", "load", "decision-framework")
    assert proc.returncode == 0, proc.stdout
    assert "隐性代价" in out_json(proc)["skill"]["content"]

    proc = run_cli("skill", "load", "no-such-skill")
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "skill_not_found"

    proc = run_cli("skill", "load", "../memory")
    assert proc.returncode != 0
    assert out_json(proc)["error"] in ("skill_not_found", "invalid_skill_name")


def test_02_lesson_recalled_by_context(tmp_path: Path):
    env = {"AGENT_MEMORY_DB": str(tmp_path / "memory.db")}
    proc = run_cli(
        "memory", "lesson", "add",
        "--domain", "代码排障",
        "--mistake", "没复现就改代码，改完才发现方向错了",
        "--rule", "先复现再改，改完跑最小验证脚本",
        "--run", "run-42",
        env_extra=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lesson = out_json(proc)["lesson"]
    assert lesson["domain"] == "代码排障"
    assert lesson["source_run_id"] == "run-42"

    proc = run_cli("memory", "lesson", "search", "复现", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    assert len(out_json(proc)["lessons"]) == 1

    proc = run_cli("memory", "context", "--query", "复现", "--limit", "5", env_extra=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ctx = out_json(proc)
    assert len(ctx["lessons"]) == 1
    assert ctx["lessons"][0]["lesson_id"] == lesson["lesson_id"]
    assert "先复现再改" in ctx["context_text"]
    assert "踩过的坑" in ctx["context_text"]

    # An unrelated query must not recall this lesson.
    proc = run_cli("memory", "context", "--query", "运费", "--limit", "5", env_extra=env)
    assert out_json(proc)["lessons"] == []

    proc = run_cli("memory", "lesson", "delete", lesson["lesson_id"], env_extra=env)
    assert proc.returncode == 0, proc.stdout
    proc = run_cli("memory", "context", "--query", "复现", "--limit", "5", env_extra=env)
    assert out_json(proc)["lessons"] == []
