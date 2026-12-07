"""v9.1 Optimal tests: Composite PK (key, scope), Slug Norm, .muse-direction.md, MEMORY.md hygiene."""
from __future__ import annotations

import json
import os
import sqlite3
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


def test_v9_1_composite_pk_same_key_across_projects(tmp_path: Path):
    """Project A and Project B can BOTH store `video_style` simultaneously without overwriting or leaking."""
    db_env = {"AGENT_MEMORY_DB": str(tmp_path / "mem.db")}

    assert run_cli("memory", "fact", "set", "quality_bar", "no placeholders", "--scope", "global", env_override=db_env).returncode == 0
    assert run_cli("memory", "fact", "set", "video_style", "silent robot story", "--scope", "project:Video_Demo", env_override=db_env).returncode == 0
    assert run_cli("memory", "fact", "set", "video_style", "voiceover + motion charts", "--scope", "project:ranking-videos", env_override=db_env).returncode == 0

    # Slug normalization: `project:video-demo` matches `project:Video_Demo`
    fa = json.loads(run_cli("memory", "fact", "get", "video_style", "--scope", "project:video-demo", env_override=db_env).stdout)
    fb = json.loads(run_cli("memory", "fact", "get", "video_style", "--scope", "project:ranking-videos", env_override=db_env).stdout)
    assert fa["fact"]["value"] == "silent robot story"
    assert fb["fact"]["value"] == "voiceover + motion charts"

    # Global context sees ONLY global
    ctx_g = json.loads(run_cli("memory", "context", "--limit", "10", env_override=db_env).stdout)
    assert [f["key"] for f in ctx_g["facts"]] == ["quality_bar"]

    # Project B context sees global + Project B (never Project A)
    ctx_b = json.loads(run_cli("memory", "context", "--scope", "project:ranking-videos", "--limit", "10", env_override=db_env).stdout)
    vals_b = {f["key"]: f["value"] for f in ctx_b["facts"]}
    assert vals_b == {"quality_bar": "no placeholders", "video_style": "voiceover + motion charts"}


def test_v9_1_direction_lock_with_project_dir_contract(tmp_path: Path):
    """direction lock --project-dir auto-derives scope, writes .muse-direction.md, and blocks silent pivots."""
    db_env = {"AGENT_MEMORY_DB": str(tmp_path / "mem.db")}
    proj_dir = tmp_path / "My_Ranking_Videos"

    p_start = run_cli("start", "--task", "制作 4 条榜单动效视频", env_override=db_env)
    assert p_start.returncode == 0
    run_id = json.loads(p_start.stdout)["run_id"]

    p_lock = run_cli(
        "direction", "lock", run_id, "口播配音 + 动效图表，保留人声与字幕",
        "--project-dir", str(proj_dir),
        env_override=db_env,
    )
    assert p_lock.returncode == 0, p_lock.stderr
    obj = json.loads(p_lock.stdout)
    assert obj["project_scope"] == "project:my-ranking-videos"
    lock_md = proj_dir / ".muse-direction.md"
    assert lock_md.is_file()
    assert "口播配音 + 动效图表" in lock_md.read_text(encoding="utf-8")

    # Unauthorized silent pivot MUST fail
    p_bad = run_cli("direction", "lock", run_id, "改成小机器人无声动画", env_override=db_env)
    assert p_bad.returncode != 0
    assert json.loads(p_bad.stdout)["error"] == "direction_locked"

    # Explicit user-confirmed pivot with --force updates both state & .muse-direction.md
    p_ok = run_cli("direction", "lock", run_id, "用户确认后改为动画版", "--project-dir", str(proj_dir), "--force", env_override=db_env)
    assert p_ok.returncode == 0
    assert "用户确认后改为动画版" in lock_md.read_text(encoding="utf-8")


def test_v9_1_auto_migrates_legacy_single_pk_db(tmp_path: Path):
    """Legacy single-PK structured_facts migrates losslessly to composite PK (key, scope)."""
    legacy_db = tmp_path / "legacy.db"
    with sqlite3.connect(str(legacy_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE structured_facts (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE semantic_memories (
                memory_id TEXT PRIMARY KEY,
                statement TEXT NOT NULL,
                confidence REAL NOT NULL,
                source_run_ids TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                last_confirmed_at TEXT NOT NULL,
                expires_at TEXT,
                sensitivity TEXT NOT NULL DEFAULT 'low'
            );
            INSERT INTO structured_facts VALUES ('quality_bar', 'strict', 'legacy', '2026-12-01T00:00:00+00:00');
            """
        )
    db_env = {"AGENT_MEMORY_DB": str(legacy_db)}
    # Now store same key under a project scope -> proves composite PK migration succeeded!
    assert run_cli("memory", "fact", "set", "quality_bar", "custom-for-proj", "--scope", "project:demo", env_override=db_env).returncode == 0
    g = json.loads(run_cli("memory", "fact", "get", "quality_bar", "--scope", "global", env_override=db_env).stdout)
    p = json.loads(run_cli("memory", "fact", "get", "quality_bar", "--scope", "project:demo", env_override=db_env).stdout)
    assert g["fact"]["value"] == "strict"
    assert p["fact"]["value"] == "custom-for-proj"


def test_v9_1_check_memory_md_flags_leaked_project_style(tmp_path: Path):
    """memory check-md flags leaked single-project styles in global section but ignores Project-Only section."""
    md = tmp_path / "MEMORY.md"
    md.write_text(
        "# MEMORY.md\n"
        "## Preferences\n"
        "- 这次改为小机器人动画故事版，不要人声和字幕\n"
        "## 单项目临时偏好（严禁跨项目迁移）\n"
        "- video-demo: 小机器人无声动画\n",
        encoding="utf-8",
    )
    res = json.loads(run_cli("memory", "check-md", "--path", str(md)).stdout)
    assert res["ok"] is True
    assert res["count"] == 1
    assert res["flagged"][0]["line"] == 3
