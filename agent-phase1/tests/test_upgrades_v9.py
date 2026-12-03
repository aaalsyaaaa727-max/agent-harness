"""Tests for v9 upgrades:
1. PageRank Citation Graph RepoMap + focus boost + max_chars budget
2. Context-aware apply_patch (Codex-style + structured) & Shadow Git snapshots
3. Context Guard FTS5 large-output offloading (ctx capture/search/get)
4. Temporal fact_history & semantic_supersede lineage
5. Perception chromium-cli honest overflow_detected=None + Playwright cache detection + autopilot review
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import autopilot, cli, context_guard, memory, patch_tool, perception, repomap


def test_repomap_v9_pagerank_focus_and_budget(tmp_path):
    # core.py is imported by a.py, b.py, c.py -> should rank highest by PageRank
    (tmp_path / "core.py").write_text("def shared_engine():\n    return 42\n", encoding="utf-8")
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("from core import shared_engine\ndef run():\n    return shared_engine()\n", encoding="utf-8")
    (tmp_path / "isolated.py").write_text("def lonely():\n    return 0\n", encoding="utf-8")

    res = repomap.build_repomap(str(tmp_path))
    assert res["entries"][0]["path"] == "core.py"
    assert res["entries"][0]["inbound_refs"] == 3

    # Focus boost pushes isolated.py to top
    focused = repomap.build_repomap(str(tmp_path), focus_files=["isolated.py"])
    assert focused["focus_files"] == ["isolated.py"]
    assert focused["entries"][0]["path"] == "isolated.py"

    # Tight budget truncates lower-ranked files cleanly
    tight = repomap.build_repomap(str(tmp_path), max_chars=140)
    assert tight["truncated"] is True
    assert tight["included_count"] < tight["file_count"]


def test_patch_tool_codex_and_ambiguity_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    f = tmp_path / "demo.py"
    f.write_text("alpha = 1\nbeta = 2\ngamma = 3\n", encoding="utf-8")

    patch_text = """*** Begin Patch
*** Update File: demo.py
@@
 alpha = 1
-beta = 2
+beta = 200
 gamma = 3
*** End Patch
"""
    res = patch_tool.apply_codex_patch(patch_text, base_dir=str(tmp_path), run_id="p-v9")
    assert res["files_patched"] == 1
    assert "beta = 200" in f.read_text(encoding="utf-8")
    assert Path(res["results"][0]["backup_path"]).is_file()

    # Ambiguity rejection: duplicated block must fail without modifying file
    dup = tmp_path / "dup.py"
    dup.write_text("x = 1\ny = 2\nx = 1\n", encoding="utf-8")
    with pytest.raises(patch_tool.PatchError) as exc_info:
        patch_tool.apply_structured_patch(str(dup), [{"before": "x = 1", "after": "x = 9"}])
    assert exc_info.value.code == "hunk_ambiguous"
    assert dup.read_text(encoding="utf-8") == "x = 1\ny = 2\nx = 1\n"


def test_shadow_git_snapshot_diff_and_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    proj = tmp_path / "myproj"
    proj.mkdir()
    (proj / "main.py").write_text("print('v1')\n", encoding="utf-8")

    s1 = patch_tool.shadow_snapshot(str(proj), message="initial")
    assert s1["created"] is True
    assert not (proj / ".git").exists()  # Never pollutes project's real .git

    (proj / "main.py").write_text("print('v2-broken')\n", encoding="utf-8")
    diff = patch_tool.shadow_diff(str(proj))
    assert "v2-broken" in diff["diff"]

    patch_tool.shadow_restore(str(proj), ref="HEAD")
    assert (proj / "main.py").read_text(encoding="utf-8") == "print('v1')\n"

    log = patch_tool.shadow_log(str(proj))
    assert len(log["snapshots"]) == 1
    assert log["snapshots"][0]["message"] == "initial"


def test_context_guard_offload_search_and_slice(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))

    # Small output stays inline
    small = context_guard.offload_output("short ok", max_inline_chars=100)
    assert small["offloaded"] is False

    # Large output offloaded to SQLite FTS5
    lines = [f"INFO step {i} compiling module_{i}" for i in range(1, 200)]
    lines[120] = "ERROR: TypeError in shader_pipeline.ts cannot read uniform uRoughness"
    big = "\n".join(lines)

    res = context_guard.offload_output(big, source="vite build", run_id="r-ctx", max_inline_chars=500)
    assert res["offloaded"] is True
    assert any("uRoughness" in ln for ln in res["error_lines"])

    hits = context_guard.search_blob(res["blob_id"], "uRoughness")
    assert hits["hit_count"] >= 1
    assert "uRoughness" in hits["hits"][0]["snippet"]

    sliced = context_guard.get_blob_lines(res["blob_id"], start_line=120, end_line=123)
    assert "121: ERROR:" in sliced["text"]


def test_memory_v9_temporal_fact_history_and_semantic_supersede(tmp_path, monkeypatch):
    db_path = tmp_path / "mem_v9.db"
    monkeypatch.setenv("AGENT_MEMORY_DB", str(db_path))
    memory.init_db(db_path)

    # Update a fact twice -> history preserves previous values
    memory.fact_set("frontend_stack", "single-file HTML", source="v5")
    r2 = memory.fact_set("frontend_stack", "React + Vite + Three.js", source="v6")
    assert r2["archived_previous"] is True
    hist = memory.fact_history("frontend_stack")
    assert hist["current"]["value"] == "React + Vite + Three.js"
    assert len(hist["history"]) == 1
    assert hist["history"][0]["value"] == "single-file HTML"
    assert hist["history"][0]["superseded_by"] == "React + Vite + Three.js"

    # Supersede semantic memory -> old excluded from default search, preserved with include_invalidated=True
    m1 = memory.semantic_add(memory.SemanticAddArgs(
        statement="默认用单文件 HTML 做所有 3D 演示",
        confidence=0.8,
        source_run_ids=["run-old"],
    ))
    sup = memory.semantic_supersede(m1["memory_id"], "默认用 React + TypeScript + Vite + Three.js 多文件工程")
    assert sup["superseded_by"] == sup["new_memory"]["memory_id"]

    active = memory.semantic_list()
    assert len(active) == 1
    assert "React" in active[0]["statement"]

    all_mems = memory.semantic_list(include_invalidated=True)
    assert len(all_mems) == 2

    # Old statement should no longer surface in active FTS5 search
    hits = memory.semantic_search("单文件 HTML")
    assert all(h["memory_id"] != m1["memory_id"] for h in hits)


def test_perception_v9_honest_cli_overflow_and_adversarial_review(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "mem_cli.db"))

    # Chromium CLI unavailable returns overflow_detected=None & measured_runtime_signals=False
    page = tmp_path / "index.html"
    page.write_text("<html><body>v9</body></html>", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    monkeypatch.setattr(perception, "_detect_chromium_bin", lambda: None)
    see = perception.perceive_web(str(page), out_dir=str(tmp_path / "shots"))
    assert see["overflow_detected"] is None
    assert see["measured_runtime_signals"] is False

    # Adversarial review brief generation via CLI
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    assert cli.main(["autopilot", "review", str(proj), "--run", "rev-v9"]) == 0
    rev = json.loads(capsys.readouterr().out)
    assert rev["ok"] is True
    assert len(rev["axes"]) == 4
    assert Path(rev["brief_path"]).is_file()

    # CLI wiring smoke for ctx + memory history + shadow
    assert cli.main(["memory", "fact", "set", "k1", "v1"]) == 0
    capsys.readouterr()
    assert cli.main(["memory", "fact", "set", "k1", "v2"]) == 0
    capsys.readouterr()
    assert cli.main(["memory", "fact", "history", "k1"]) == 0
    fh = json.loads(capsys.readouterr().out)
    assert len(fh["history"]) == 1
