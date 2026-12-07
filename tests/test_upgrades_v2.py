"""v2 Multi-dimensional upgrade tests — real subprocess + unit checks."""
from __future__ import annotations

import errno
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import logs_mgmt, memory as memory_mod, passthrough, skills as skills_mod  # noqa: E402
from evals.skill_eval import run_skill_eval  # noqa: E402


def run_cli(*argv: str, env_extra: dict | None = None):
    env = {**os.environ, **(env_extra or {})}
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *argv],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def out_json(proc) -> dict:
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture()
def v2_env(tmp_path: Path):
    core = ROOT / "skills"
    local = tmp_path / "custom-skills"
    local.mkdir()
    # Local skill with references/
    sdir = local / "muse-card-motion"
    (sdir / "references").mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        "---\nname: muse-card-motion\ndescription: \"前端卡片交互动效与微交互规范\"\n---\n# muse-card-motion\n",
        encoding="utf-8",
    )
    (sdir / "references" / "timing.md").write_text("# Timing\n150-250ms ease-out\n", encoding="utf-8")

    catalog = {
        "total": 3,
        "skills": [
            {
                "id": "realtime-news-digest",
                "name": "realtime-news-digest",
                "description": "Aggregate real-time trending news and hot-topic briefings.",
                "description_zh_refined": "实时热点新闻抓取与资讯简报汇总。",
                "description_en_refined": "Aggregate real-time trending news and hot-topic briefings.",
                "category_refined": "自媒体内容",
                "func": "自媒体内容",
                "keywords": ["热点", "实时", "新闻", "资讯", "trending", "news"],
                "status": "direct",
            },
            {
                "id": "data-scientist-ml",
                "name": "data-scientist-ml",
                "description": "Machine learning, statistical modeling, and data science.",
                "description_zh_refined": "数据科学建模、机器学习与统计分析。",
                "description_en_refined": "Machine learning, statistical modeling, and data science.",
                "category_refined": "数据与分析",
                "func": "数据与分析",
                "keywords": ["数据科学", "机器学习", "data-science", "pandas"],
                "status": "direct",
            },
            {
                "id": "dup-news-copy",
                "name": "dup-news-copy",
                "description": "Duplicate news skill.",
                "description_zh_refined": "实时热点新闻抓取与资讯简报汇总。",
                "keywords": ["热点", "实时", "新闻"],
                "duplicate_of": "realtime-news-digest",
                "duplicate_action": "drop",
                "status": "direct",
            },
        ],
    }
    bi = tmp_path / "bilingual.json"
    ref = tmp_path / "refined.json"
    bi.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    ref.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    return {
        "AGENT_SKILLS_DIR": str(core),
        "AGENT_CUSTOM_SKILLS_DIR": str(local),
        "AGENT_BILINGUAL_JSON": str(bi),
        "AGENT_REFINED_JSON": str(ref),
        "AGENT_SKILL_INDEX_CACHE": str(tmp_path / "skill_index.json"),
        "AGENT_MEMORY_DB": str(tmp_path / "memory.db"),
    }


def test_01_skill_pick_multi_angle_and_negative_rejection(v2_env):
    proc = run_cli("skill", "pick", "整理今天全网最新热点新闻与实时资讯简报", env_extra=v2_env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    res = out_json(proc)
    assert res["ok"] is True
    picked_names = [p["name"] for p in res["picked"]]
    assert "realtime-news-digest" in picked_names
    assert "data-scientist-ml" not in picked_names
    assert "dup-news-copy" not in picked_names
    assert len(res["angles_used"]) >= 2

    # Out-of-domain casual query should pick nothing ("宁缺毋滥")
    proc2 = run_cli("skill", "pick", "今天晚饭吃什么家常菜好呢", env_extra=v2_env)
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert out_json(proc2)["picked"] == []


def test_02_skill_feedback_and_local_cache_reindex(v2_env):
    # Reindex local Layer B cache
    proc = run_cli("skill", "reindex", env_extra=v2_env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    reidx = out_json(proc)
    assert reidx["count"] == 1
    assert Path(reidx["cache_path"]).is_file()

    # Record mismatch feedback on realtime-news-digest and useful on muse-card-motion
    p1 = run_cli("skill", "feedback", "muse-card-motion", "--useful", "--note", "卡片动效很好用", env_extra=v2_env)
    assert p1.returncode == 0, p1.stdout
    assert out_json(p1)["feedback"]["useful_count"] == 1

    p2 = run_cli("skill", "feedback", "realtime-news-digest", "--mismatch", "--note", "测试降权", env_extra=v2_env)
    assert p2.returncode == 0, p2.stdout
    assert out_json(p2)["feedback"]["mismatch_count"] == 1


def test_03_skill_run_ref_supports_layer_b(v2_env):
    proc = run_cli("skill", "run-ref", "muse-card-motion", "references/timing.md", env_extra=v2_env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ref = out_json(proc)["ref"]
    assert ref["layer"] == "local"
    assert "150-250ms" in ref["content"]


def test_04_autopilot_start_brake_chat_and_ship(v2_env):
    # Brake word -> discuss_only, no run created
    p_brake = run_cli("autopilot", "start", "--task", "先聊聊，别动手：我想做一个知识库工具", env_extra=v2_env)
    assert p_brake.returncode == 0, p_brake.stdout
    b = out_json(p_brake)
    assert b["route_decision"]["route"] == "discuss_only"
    assert b["run_id"] is None

    # Casual chat -> chat, no run created
    p_chat = run_cli("autopilot", "start", "--task", "你好", env_extra=v2_env)
    assert p_chat.returncode == 0
    assert out_json(p_chat)["route_decision"]["route"] == "chat"

    # Real task -> ship, creates run + 4-step plan + picks skills
    p_ship = run_cli("autopilot", "start", "--task", "帮我用前端卡片动效做一个新闻热点展示页面", env_extra=v2_env)
    assert p_ship.returncode == 0, p_ship.stdout + p_ship.stderr
    s = out_json(p_ship)
    assert s["route_decision"]["route"] == "ship"
    assert s["run_id"] is not None
    assert len(s["plan_steps"]) == 5
    assert "idea-to-ship" in s["delivery_skills"]
    assert len(s["picked_skills"]) >= 1


def test_05_autopilot_check_quality_bar(tmp_path: Path):
    dirty = tmp_path / "dirty_proj"
    dirty.mkdir()
    (dirty / "main.py").write_text("def f():\n    # TODO implement\n    key = " + repr("sk-" + "x"*24) + "\n", encoding="utf-8")  # autopilot: ignore
    p_fail = run_cli("autopilot", "check", str(dirty))
    assert p_fail.returncode == 2
    res_fail = out_json(p_fail)
    assert res_fail["pass"] is False
    issues = {i["issue"] for i in res_fail["blocking_issues"]}
    assert "placeholder_todo" in issues
    assert "secret_leak_openai_like_key" in issues

    clean = tmp_path / "clean_proj"
    clean.mkdir()
    (clean / "README.md").write_text("# Clean\nRun pytest.\n", encoding="utf-8")
    (clean / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (clean / "test_app.py").write_text("from app import add\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")
    p_ok = run_cli("autopilot", "check", str(clean))
    assert p_ok.returncode == 0, p_ok.stdout
    res_ok = out_json(p_ok)
    assert res_ok["pass"] is True
    assert res_ok["warning_count"] == 0


def test_06_memory_spaceless_chinese_search_and_wal(tmp_path: Path):
    db_path = tmp_path / "wal_mem.db"
    env = {"AGENT_MEMORY_DB": str(db_path)}
    p = run_cli(
        "memory", "lesson", "add",
        "--domain", "代码排障",
        "--mistake", "没复现就盲改代码",
        "--rule", "必须先复现再定位根因",
        env_extra=env,
    )
    assert p.returncode == 0
    # Spaceless Chinese query that previously failed naive .split()
    p_ctx = run_cli("memory", "context", "--query", "帮我做代码排障", "--limit", "5", env_extra=env)
    assert p_ctx.returncode == 0
    ctx = out_json(p_ctx)
    assert len(ctx["lessons"]) == 1
    assert "先复现" in ctx["lessons"][0]["rule"]

    # Verify WAL journal mode is active
    with sqlite3.connect(str(db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(mode).lower() == "wal"


def test_07_passthrough_overlay_eperm_fallback(tmp_path: Path):
    target = tmp_path / "AGENTS.md"
    target.write_text("old content longer than new", encoding="utf-8")

    orig_write_text = Path.write_text

    def fake_write_text(self, *args, **kwargs):
        if self == target:
            raise OSError(errno.EPERM, "Operation not permitted")
        return orig_write_text(self, *args, **kwargs)

    with mock.patch.object(Path, "write_text", fake_write_text):
        mode = passthrough._write_text_safe(target, "new short")
    assert mode == "r+"
    assert target.read_text(encoding="utf-8") == "new short"


def test_08_logs_stats_and_safe_prune(tmp_path: Path):
    fake_logs = tmp_path / "logs"
    fake_logs.mkdir()
    old_done = fake_logs / "state_old123.json"
    old_done.write_text(json.dumps({"run_id": "old123", "status": "completed"}), encoding="utf-8")
    old_active = fake_logs / "state_act456.json"
    old_active.write_text(json.dumps({"run_id": "act456", "status": "active"}), encoding="utf-8")

    old_ts = time.time() - 30 * 86400
    os.utime(old_done, (old_ts, old_ts))
    os.utime(old_active, (old_ts, old_ts))

    stats = logs_mgmt.logs_stats(fake_logs)
    assert stats["active_runs"] == 1
    assert stats["categories"]["states"]["files"] == 2

    preview = logs_mgmt.logs_prune(keep_days=14, dry_run=True, logs_dir=fake_logs)
    assert preview["candidate_count"] == 1
    assert preview["archived_count"] == 0
    assert old_done.exists()

    applied = logs_mgmt.logs_prune(keep_days=14, dry_run=False, logs_dir=fake_logs)
    assert applied["archived_count"] == 1
    assert not old_done.exists()
    assert old_active.exists()  # active run MUST be protected


def test_09_skill_eval_benchmark_passes():
    report = run_skill_eval()
    assert report["total"] == 12
    assert report["overall_pass_rate"] == 1.0, report
    assert report["forbidden_violations"] == 0
    assert report["positive_top3_hit_rate"] == 1.0
    assert report["negative_clean_rate"] == 1.0
