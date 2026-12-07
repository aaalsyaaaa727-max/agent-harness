"""Tests for v8 upgrades: Orchestrator v8 (status/retry/join+worktree merge/upstream handoff),
Environment Perception (autopilot see), and Memory v8 (SQLite FTS5 BM25 + consolidate)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import cli, memory, orchestrator, perception


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "muse-test@local")
    _git(repo, "config", "user.name", "Muse Test")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


# ------------------------------------------------------------------ Orchestrator v8
def test_orch_worktree_parallel_merge_cleanup_and_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    repo = _init_git_repo(tmp_path)

    run_id = "v8-wt-ok"
    orchestrator.init_orchestrator(run_id, {
        "goal": "Parallel specialists in isolated git worktrees",
        "nodes": [
            {"id": "ui", "title": "Build UI", "role": "frontend", "owned_paths": ["src/ui.txt"]},
            {"id": "api", "title": "Build API", "role": "backend", "owned_paths": ["src/api.txt"]},
            {"id": "review", "title": "Final check", "role": "reviewer", "depends_on": ["ui", "api"]},
        ],
    })

    # Dispatch ui and api in parallel with real git worktrees
    disp = orchestrator.dispatch_ready(run_id, repo_dir=str(repo), use_worktree=True)
    assert disp["dispatched_count"] == 2
    by_id = {d["node_id"]: d for d in disp["dispatches"]}

    # Each specialist commits in its isolated worktree
    for nid, rel, content in [
        ("ui", "src/ui.txt", "ui-ready\n"),
        ("api", "src/api.txt", "api-ready\n"),
    ]:
        wt = Path(by_id[nid]["worktree_path"])
        assert wt.is_dir()
        f = wt / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
        _git(wt, "add", rel)
        _git(wt, "commit", "-m", f"add {rel}")
        orchestrator.record_step(run_id, {
            "node_id": nid,
            "node_status": "done",
            "artifacts": [rel],
            "agent_id": f"agent-{nid}",
            "note": f"{nid} finished cleanly",
            "making_progress": True,
        })

    # Status overview before review node
    st = orchestrator.orch_status(run_id)
    assert st["counts"]["done"] == 2
    assert st["ready_nodes"] == ["review"]
    assert "ui" in st["status_text"]

    # Join barrier must reject while review is still pending
    with pytest.raises(orchestrator.OrchestratorError) as exc_info:
        orchestrator.join_orchestrator(run_id, repo_dir=str(repo), merge=True, verify_cmd="true")
    assert exc_info.value.code == "join_not_ready"

    # Dispatch downstream review node and verify upstream artifact/note propagation
    disp2 = orchestrator.dispatch_ready(run_id)
    assert disp2["dispatched_count"] == 1
    upstream = disp2["dispatches"][0]["private_brief"]["upstream_outputs"]
    assert {u["node_id"] for u in upstream} == {"ui", "api"}
    assert any("src/ui.txt" in u["artifacts"] for u in upstream)
    assert any("ui finished cleanly" in u["notes"] for u in upstream)

    (repo / "review.txt").write_text("reviewed\n", encoding="utf-8")
    orchestrator.record_step(run_id, {
        "node_id": "review",
        "node_status": "done",
        "agent_id": "agent-review",
        "artifacts": [str(repo / "review.txt")],
        "is_complete": True,
        "making_progress": True,
    })

    # Join with real merge + cleanup + verify_cmd
    joined = orchestrator.join_orchestrator(
        run_id,
        repo_dir=str(repo),
        merge=True,
        cleanup=True,
        verify_cmd="test -f src/ui.txt && test -f src/api.txt",
    )
    assert joined["pass"] is True
    assert len(joined["merged_branches"]) == 2
    assert len(joined["cleaned_worktrees"]) == 2
    assert (repo / "src/ui.txt").read_text(encoding="utf-8") == "ui-ready\n"
    assert (repo / "src/api.txt").read_text(encoding="utf-8") == "api-ready\n"
    for d in by_id.values():
        assert not Path(d["worktree_path"]).exists()


def test_orch_merge_conflict_aborts_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    repo = _init_git_repo(tmp_path)
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "add shared")

    run_id = "v8-wt-conflict"
    orchestrator.init_orchestrator(run_id, {
        "goal": "Trigger clean merge conflict abort",
        "nodes": [
            {"id": "a", "title": "Edit A", "role": "dev"},
            {"id": "b", "title": "Edit B", "role": "dev"},
        ],
    })
    disp = orchestrator.dispatch_ready(run_id, repo_dir=str(repo), use_worktree=True)
    for d, val in zip(disp["dispatches"], ["branch-A\n", "branch-B\n"]):
        wt = Path(d["worktree_path"])
        (wt / "shared.txt").write_text(val, encoding="utf-8")
        _git(wt, "add", "shared.txt")
        _git(wt, "commit", "-m", f"edit {d['node_id']}")
        orchestrator.record_step(run_id, {"node_id": d["node_id"], "node_status": "done", "agent_id": f"agent-{d['node_id']}", "artifacts": ["shared.txt"]})

    with pytest.raises(orchestrator.OrchestratorError) as exc_info:
        orchestrator.join_orchestrator(run_id, repo_dir=str(repo), merge=True, verify_cmd="true")
    assert exc_info.value.code == "merge_conflict"
    # Ensure MERGE_HEAD is absent (clean abort)
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_orch_retry_policy_and_running_path_conflict(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    run_id = "v8-retry"
    orchestrator.init_orchestrator(run_id, {
        "goal": "Bounded retry + running path conflict",
        "nodes": [
            {"id": "n1", "title": "Flaky task", "role": "dev", "max_retries": 1, "owned_paths": ["app/a.py"]},
            {"id": "n2", "title": "Second task", "role": "dev", "depends_on": ["n1"], "owned_paths": ["app/a.py"]},
        ],
    })
    # Attempt 1 fails
    orchestrator.dispatch_ready(run_id)
    orchestrator.record_step(run_id, {"node_id": "n1", "node_status": "failed", "note": "syntax error"})

    # Retry #1 allowed (attempts=1 <= max_retries=1)
    ret = orchestrator.retry_node(run_id, "n1", note="fix missing colon")
    assert ret["ready_nodes"] == ["n1"]

    # Attempt 2 fails
    disp2 = orchestrator.dispatch_ready(run_id)
    assert disp2["dispatches"][0]["attempt"] == 2
    assert any("fix missing colon" in note for note in disp2["dispatches"][0]["private_brief"]["prior_notes"])
    orchestrator.record_step(run_id, {"node_id": "n1", "node_status": "failed"})

    # Retry #2 must raise retry_exhausted (attempts=2 > max_retries=1)
    with pytest.raises(orchestrator.OrchestratorError) as exc_info:
        orchestrator.retry_node(run_id, "n1")
    assert exc_info.value.code == "retry_exhausted"


# ------------------------------------------------------------------ Perception v8
def test_perceive_web_ephemeral_server_and_playwright_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    site = tmp_path / "dist"
    site.mkdir()
    (site / "index.html").write_text("<!doctype html><html><title>Muse 3D</title><body>OK</body></html>", encoding="utf-8")

    observed: dict = {}

    def _fake_pw(url: str, out_dir: Path, viewports, wait_ms: int) -> dict:
        with urllib.request.urlopen(url, timeout=5) as resp:
            observed["status"] = resp.status
            observed["body"] = resp.read().decode("utf-8")
        shot = out_dir / "viewport_1280x800.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n")
        return {
            "engine": "playwright",
            "pass": True,
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "overflow_detected": False,
            "viewports": [{"viewport": "1280x800", "overflow_x": False, "screenshot": str(shot)}],
            "screenshots": [str(shot)],
        }

    # Inject a dummy playwright.sync_api module so ImportError is not raised
    import types
    fake_pw_pkg = types.ModuleType("playwright")
    fake_pw_sync = types.ModuleType("playwright.sync_api")
    monkeypatch.setitem(sys.modules, "playwright", fake_pw_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_pw_sync)
    monkeypatch.setattr(perception, "_run_with_playwright", _fake_pw)

    res = perception.perceive_web(str(site), run_id="see-demo")
    assert res["pass"] is True
    assert res["engine"] == "playwright"
    assert observed["status"] == 200
    assert "Muse 3D" in observed["body"]
    report_path = Path(res["report_path"])
    assert report_path.is_file()
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["engine"] == "playwright"


def test_perceive_web_graceful_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    html_file = tmp_path / "page.html"
    html_file.write_text("<html><body>hello</body></html>", encoding="utf-8")

    # Force ImportError on playwright and no chromium binary
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    monkeypatch.setattr(perception, "_detect_chromium_bin", lambda: None)

    res = perception.perceive_web(str(html_file), run_id="see-unavail")
    assert res["engine"] == "unavailable"
    assert res["pass"] is False
    assert Path(res["report_path"]).is_file()


# ------------------------------------------------------------------ Memory v8 (FTS5 + consolidate)
def test_memory_fts5_bm25_and_consolidate(tmp_path, monkeypatch):
    db_path = tmp_path / "mem.db"
    monkeypatch.setenv("AGENT_MEMORY_DB", str(db_path))
    memory.init_db(db_path)

    # Confirm FTS5 virtual tables exist in SQLite
    with sqlite3.connect(db_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "semantic_fts" in tables
    assert "lessons_fts" in tables

    # Add bilingual memories + 1 expired + 1 near-duplicate
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    memory.semantic_add(memory.SemanticAddArgs(
        statement="三维材质工作台默认使用 Three.js 与离线 Draco 解码器",
        confidence=0.7,
        source_run_ids=["run-1"],
    ))
    memory.semantic_add(memory.SemanticAddArgs(
        statement="三维材质工作台默认使用 Three.js 与离线 Draco 解码器",
        confidence=0.95,
        source_run_ids=["run-2"],
    ))
    memory.semantic_add(memory.SemanticAddArgs(
        statement="临时过期记忆：测试环境端口 9999",
        confidence=0.5,
        expires_at=past,
    ))
    memory.semantic_add(memory.SemanticAddArgs(
        statement="Python CLI keeps zero external API keys and uses SQLite FTS5",
        confidence=0.9,
        source_run_ids=["run-3"],
    ))

    # FTS5 Chinese + English search
    zh_hits = memory.semantic_search("离线 Draco 解码器")
    assert len(zh_hits) >= 1
    assert "Draco" in zh_hits[0]["statement"]

    en_hits = memory.semantic_search("SQLite FTS5")
    assert len(en_hits) == 1
    assert "FTS5" in en_hits[0]["statement"]

    # Add duplicate lessons in same domain + distinct lesson
    memory.lesson_add("web3d", "忘记打包 draco_decoder.wasm 导致离线白屏", "始终把 Draco 解码器放进 public/draco/")
    memory.lesson_add("web3d", "忘记打包 draco_decoder.wasm 导致离线白屏", "始终把 Draco 解码器放进 public/draco/")
    memory.lesson_add("git", "直接 force push 覆盖他人提交", "合并前先 fetch 并在独立 worktree 验证")

    lesson_hits = memory.lesson_search("draco_decoder 离线白屏")
    assert len(lesson_hits) >= 1
    assert lesson_hits[0]["domain"] == "web3d"

    # Dry-run consolidation should report without modifying DB
    dry = memory.consolidate_memories(dry_run=True)
    assert dry["dry_run"] is True
    assert dry["expired_semantic_count"] == 1
    assert dry["merged_semantic_count"] == 1
    assert dry["deduped_lesson_count"] == 1
    assert len(memory.semantic_list(include_expired=True)) == 4
    assert len(memory.lesson_list()) == 3

    # Apply consolidation
    applied = memory.consolidate_memories(dry_run=False)
    assert applied["dry_run"] is False
    assert applied["expired_semantic_count"] == 1
    assert applied["merged_semantic_count"] == 1
    assert applied["deduped_lesson_count"] == 1

    remaining_mems = memory.semantic_list(include_expired=True)
    assert len(remaining_mems) == 2
    draco_mem = [m for m in remaining_mems if "Draco" in m["statement"]][0]
    assert draco_mem["confidence"] == 0.95
    assert set(draco_mem["source_run_ids"]) == {"run-1", "run-2"}
    assert len(memory.lesson_list()) == 2


def test_cli_v8_subcommands(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "cli_mem.db"))
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "cli_logs"))

    # memory consolidate CLI (dry-run & --apply)
    assert cli.main(["memory", "consolidate"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True

    assert cli.main(["memory", "consolidate", "--apply"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["dry_run"] is False

    # orch init + status + dispatch + step + join CLI
    plan = json.dumps({"goal": "CLI v8 check", "nodes": [{"id": "s1", "title": "Step 1", "role": "dev"}]})
    assert cli.main(["orch", "init", "cli-v8", plan]) == 0
    capsys.readouterr()
    assert cli.main(["orch", "status", "cli-v8"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["ready_nodes"] == ["s1"]

    assert cli.main(["orch", "dispatch", "cli-v8"]) == 0
    capsys.readouterr()
    artifact = tmp_path / "s1.txt"; artifact.write_text("done\n", encoding="utf-8")
    step_payload = json.dumps({"node_id": "s1", "node_status": "done", "agent_id": "agent-s1", "artifacts": [str(artifact)], "is_complete": True})
    assert cli.main(["orch", "step", "cli-v8", step_payload]) == 0
    capsys.readouterr()
    assert cli.main(["orch", "join", "cli-v8", "--verify-cmd", "true"]) == 0
    joined = json.loads(capsys.readouterr().out)
    assert joined["pass"] is True

    # autopilot see CLI (graceful unavailable when mocked)
    page = tmp_path / "index.html"
    page.write_text("<html><body>cli-see</body></html>", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    monkeypatch.setattr(perception, "_detect_chromium_bin", lambda: None)
    assert cli.main(["autopilot", "see", str(page), "--run", "cli-see", "--out-dir", str(tmp_path / "shots")]) == 2
    see_out = json.loads(capsys.readouterr().out)
    assert see_out["engine"] == "unavailable"
