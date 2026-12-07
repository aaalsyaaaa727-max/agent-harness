"""Learn-layer tests — real subprocess runs, no mocks.

The Learn pivot (2026-11-30) removed the guard layer and the gate:
there is no step budget, no failure lock, no whitelist, no
citation validation, and no md5 locking any more. These tests
prove the replacement — passthrough + progressive skills +
lessons + one-command context assembly.

Nothing here touches the real database or real files: memory
tests point AGENT_MEMORY_DB at a tmp_path file, and file ops
write under tmp_path only.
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
        timeout=60,
        env=env,
    )


def out_json(proc) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


def start_run(task: str = "learn-layer test") -> str:
    proc = run_cli("start", "--simple", "--task", task)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["run_id"]


def test_01_ten_ops_zero_interception(tmp_path: Path):
    """No guardrails: 10 mixed ops in a row, zero interception."""
    run_id = start_run()
    target = tmp_path / "note.txt"
    ops = [
        ("write_file", {"path": str(target), "content": "hello"}),
        ("run_command", {"command": "echo one"}),
        ("run_command", {"command": "false"}),  # exit 1: normal result
        ("write_file", {"path": str(target), "content": "hello again"}),
        ("run_command", {"command": "echo two | tr a-z A-Z"}),
        ("read_doc", {"doc_id": "doc-01"}),
        ("list_docs", {}),
        ("run_command", {"command": "exit 3"}),  # another non-zero exit
        ("search_docs", {"query": "退货"}),
        ("delete_file", {"path": str(target)}),
    ]
    for tool, args in ops:
        proc = run_cli("call", run_id, tool, json.dumps(args, ensure_ascii=False))
        assert proc.returncode == 0, f"{tool} {args} failed: {proc.stdout}"
        body = out_json(proc)
        assert body["ok"] is True
        assert "blocked" not in proc.stdout
        assert "budget_exceeded" not in proc.stdout
    # Non-zero exits came back as data, not as failures.
    proc = run_cli("call", run_id, "run_command", '{"command": "false"}')
    assert out_json(proc)["result"]["exit_code"] == 1
    # The run is still usable afterwards, and submit takes a payload
    # with no citations at all.
    proc = run_cli("call", run_id, "list_docs", "{}")
    assert proc.returncode == 0, proc.stdout
    proc = run_cli(
        "submit", run_id,
        json.dumps({"status": "done", "answer": "done, no citations needed"}),
    )
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["status"] == "completed"
    assert not target.exists()


def test_02_skill_three_stage_loading():
    """Discovery -> Activation -> Execution, each stage separate."""
    # Stage 1 — Discovery: names + triggers only, no body leaks.
    proc = run_cli("skill", "list")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    names = [s["name"] for s in out_json(proc)["skills"]]
    assert names == ["code-master", "decision-framework", "deep-analysis", "flagship-craft", "idea-to-ship", "ship-code", "ship-content"]
    assert "禁止盲猜" not in proc.stdout
    assert "反方视角" not in proc.stdout
    assert "隐性代价" not in proc.stdout
    assert "决策矩阵" not in proc.stdout
    assert "吞料定案" not in proc.stdout
    assert "严禁只写片段" not in proc.stdout
    assert "去水润色" not in proc.stdout

    # Stage 2 — Activation: the full SKILL.md of the chosen skill.
    proc = run_cli("skill", "load", "code-master")
    assert proc.returncode == 0, proc.stdout
    assert "禁止盲猜" in out_json(proc)["skill"]["content"]
    proc = run_cli("skill", "load", "decision-framework")
    assert "隐性代价" in out_json(proc)["skill"]["content"]

    # Stage 3 — Execution: a supporting reference file, on demand.
    proc = run_cli(
        "skill", "run-ref", "decision-framework", "references/decision-matrix.md"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ref = out_json(proc)["ref"]
    assert ref["name"] == "decision-framework"
    assert "决策矩阵" in ref["content"]

    # Traversal and unknown skills are refused (path safety, not a
    # content guardrail: the file must live under the skill dir).
    proc = run_cli("skill", "run-ref", "decision-framework", "../deep-analysis/SKILL.md")
    assert proc.returncode != 0
    proc = run_cli("skill", "run-ref", "decision-framework", "/etc/passwd")
    assert proc.returncode != 0
    proc = run_cli("skill", "run-ref", "no-such-skill", "references/x.md")
    assert proc.returncode != 0


def test_03_lesson_add_and_recall(tmp_path: Path):
    env = {"AGENT_MEMORY_DB": str(tmp_path / "memory.db")}
    proc = run_cli(
        "memory", "lesson", "add",
        "--domain", "代码排障",
        "--mistake", "没复现就改代码，改完才发现方向错了",
        "--rule", "先复现再改，改完跑最小验证脚本",
        env_extra=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lesson_id = out_json(proc)["lesson"]["lesson_id"]

    proc = run_cli("memory", "lesson", "search", "复现", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    found = out_json(proc)["lessons"]
    assert [lesson["lesson_id"] for lesson in found] == [lesson_id]

    proc = run_cli("memory", "context", "--query", "复现", "--limit", "5", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    ctx = out_json(proc)
    assert len(ctx["lessons"]) == 1
    assert "先复现再改" in ctx["context_text"]


def test_04_learn_context_assembles_all(tmp_path: Path):
    env = {"AGENT_MEMORY_DB": str(tmp_path / "memory.db")}
    run_cli("memory", "fact", "set", "return_policy", "30天", "--source", "doc-01", env_extra=env)
    run_cli(
        "memory", "semantic", "add",
        json.dumps(
            {"statement": "写代码时偏好简洁直接的写法", "confidence": 0.9,
             "source_run_ids": ["run-1"]},
            ensure_ascii=False,
        ),
        env_extra=env,
    )
    run_cli(
        "memory", "lesson", "add",
        "--domain", "代码排障",
        "--mistake", "没复现就改代码",
        "--rule", "先复现再改",
        env_extra=env,
    )
    run_id = start_run("修代码排障流程")
    run_cli("plan", run_id, '["复现问题", "定位根因"]')
    run_cli("checkpoint", run_id, "--step", "0", "--note", "已复现")

    proc = run_cli(
        "learn", "context", "--query", "代码", "--run", run_id, "--limit", "5",
        env_extra=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ctx = out_json(proc)

    # Repository map (structural, not counted against the limit).
    assert "app/cli.py" in ctx["repository_map"]
    assert "app/cli.py" in ctx["context_text"]
    # Current task progress.
    assert ctx["progress"] is not None
    assert "修代码排障流程" in ctx["progress"]["context_text"]
    assert "1/2" in ctx["progress"]["context_text"]
    # Exact fact.
    assert any(f["key"] == "return_policy" and f["value"] == "30天" for f in ctx["facts"])
    # Relevant semantic memory.
    assert any("简洁直接" in m["statement"] for m in ctx["semantic_memories"])
    # Matching lesson.
    assert any("先复现再改" in lesson["rule"] for lesson in ctx["lessons"])
    assert "Lessons learned" in ctx["context_text"]
    # Matching skill summaries only — the SKILL.md body must not leak.
    assert any(s["name"] == "code-master" for s in ctx["skills"])
    assert "禁止盲猜" not in ctx["context_text"]
    # The assembled text carries all four memory/skill parts.
    assert "30天" in ctx["context_text"]
    assert "简洁直接" in ctx["context_text"]
    assert "先复现再改" in ctx["context_text"]
    assert "code-master" in ctx["context_text"]
