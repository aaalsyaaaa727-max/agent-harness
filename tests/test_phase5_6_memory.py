"""Phase 5 memory tests — real subprocess runs, no mocks.

Memory tests use a throwaway SQLite file (AGENT_MEMORY_DB under
tmp_path) so the real data/memory.db is never touched.

1. Structured facts: set / get / overwrite / delete.
2. Semantic memories: provenance + confidence on write; expired
   memories (past expires_at) are invisible to search/list;
   delete removes them; confirm refreshes last_confirmed_at.
3. `memory context` merges exact facts + unexpired semantic
   memories under the --limit cap.

(The Phase 6 gate test that used to be test_04 was removed in the
2026-11-30 Learn pivot: app/gate.py was deleted along with the
guard layer, so there is no gate to test any more.)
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


def mem_env(tmp_path: Path) -> dict:
    return {"AGENT_MEMORY_DB": str(tmp_path / "memory.db")}


def test_01_facts_set_get_overwrite_delete(tmp_path: Path):
    env = mem_env(tmp_path)
    proc = run_cli("memory", "fact", "set", "return_policy", "30天", "--source", "doc-01", env_extra=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out_json(proc)["fact"]["value"] == "30天"

    proc = run_cli("memory", "fact", "get", "return_policy", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["fact"]["value"] == "30天"
    assert out_json(proc)["fact"]["source"] == "doc-01"

    proc = run_cli("memory", "fact", "set", "return_policy", "15天", "--source", "doc-06", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    proc = run_cli("memory", "fact", "get", "return_policy", env_extra=env)
    assert out_json(proc)["fact"]["value"] == "15天"
    assert out_json(proc)["fact"]["source"] == "doc-06"

    proc = run_cli("memory", "fact", "list", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    assert [f["key"] for f in out_json(proc)["facts"]] == ["return_policy"]

    proc = run_cli("memory", "fact", "delete", "return_policy", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["deleted"] is True

    proc = run_cli("memory", "fact", "get", "return_policy", env_extra=env)
    assert proc.returncode != 0
    assert out_json(proc)["error"] == "fact_not_found"

    proc = run_cli("memory", "fact", "list", env_extra=env)
    assert out_json(proc)["facts"] == []


def _add_semantic(env: dict, statement: str, confidence: float = 0.9, expires_at=None, sensitivity="low"):
    payload: dict = {
        "statement": statement,
        "confidence": confidence,
        "source_run_ids": ["run-1"],
        "sensitivity": sensitivity,
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at
    proc = run_cli("memory", "semantic", "add", json.dumps(payload, ensure_ascii=False), env_extra=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_json(proc)["memory"]


def test_02_semantic_provenance_expiry_and_delete(tmp_path: Path):
    env = mem_env(tmp_path)
    mem = _add_semantic(env, "偏好简洁的技术回答", confidence=0.86, sensitivity="medium")
    assert mem["confidence"] == 0.86
    assert mem["source_run_ids"] == ["run-1"]
    assert mem["sensitivity"] == "medium"
    assert mem["expires_at"] is None
    memory_id = mem["memory_id"]

    proc = run_cli("memory", "semantic", "search", "简洁", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    found = out_json(proc)["memories"]
    assert [m["memory_id"] for m in found] == [memory_id]

    # An expired memory is written fine but never surfaces.
    _add_semantic(
        env,
        "过期的旧偏好：喜欢长篇大论",
        confidence=0.9,
        expires_at="2020-01-01T00:00:00+00:00",
    )
    proc = run_cli("memory", "semantic", "search", "偏好", env_extra=env)
    statements = [m["statement"] for m in out_json(proc)["memories"]]
    assert "偏好简洁的技术回答" in statements
    assert "过期的旧偏好：喜欢长篇大论" not in statements
    proc = run_cli("memory", "semantic", "list", env_extra=env)
    assert [m["statement"] for m in out_json(proc)["memories"]] == ["偏好简洁的技术回答"]
    # ...unless explicitly asked for expired ones.
    proc = run_cli("memory", "semantic", "list", "--include-expired", env_extra=env)
    assert len(out_json(proc)["memories"]) == 2

    proc = run_cli("memory", "semantic", "confirm", memory_id, env_extra=env)
    assert proc.returncode == 0, proc.stdout
    assert out_json(proc)["memory"]["last_confirmed_at"]

    proc = run_cli("memory", "semantic", "delete", memory_id, env_extra=env)
    assert proc.returncode == 0, proc.stdout
    proc = run_cli("memory", "semantic", "search", "简洁", env_extra=env)
    assert out_json(proc)["memories"] == []


def test_03_context_merges_facts_and_memories_under_limit(tmp_path: Path):
    env = mem_env(tmp_path)
    run_cli("memory", "fact", "set", "return_policy", "30天", "--source", "doc-01", env_extra=env)
    run_cli("memory", "fact", "set", "free_shipping", "99元", "--source", "doc-02", env_extra=env)
    _add_semantic(env, "偏好简洁的技术回答")
    _add_semantic(env, "做页面时按四层系统验收")

    proc = run_cli("memory", "context", "--limit", "3", env_extra=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ctx = out_json(proc)
    assert ctx["total"] == 3
    assert ctx["total"] <= ctx["limit"] == 3
    assert len(ctx["facts"]) + len(ctx["semantic_memories"]) == 3
    assert "return_policy" in ctx["context_text"]
    assert "free_shipping" in ctx["context_text"]

    proc = run_cli("memory", "context", "--query", "简洁", "--limit", "5", env_extra=env)
    assert proc.returncode == 0, proc.stdout
    ctx = out_json(proc)
    assert any("简洁" in m["statement"] for m in ctx["semantic_memories"])
    assert "偏好简洁的技术回答" in ctx["context_text"]
