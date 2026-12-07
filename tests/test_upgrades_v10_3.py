"""v10.3 tests: Autonomous Skill Discovery, Bilingual/Domain/Feedback Recall, Skill-Seeking Specialists."""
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


def test_v10_3_bilingual_synonym_and_domain_weighted_recall(tmp_path: Path):
    """Chinese query ('液态玻璃') finds English-only skill ('glassmorphism'), and --domain boosts right category."""
    cat = tmp_path / "bilingual.json"
    cat.write_text(
        json.dumps({
            "skills": [
                {
                    "id": "glass-ui",
                    "name": "glass-ui",
                    "category": "前端设计",
                    "func": "3D与动效",
                    "description_en": "Build frosted glassmorphism and liquid glass shaders with Three.js",
                    "description_zh": "",
                },
                {
                    "id": "promo-clip",
                    "name": "promo-clip",
                    "category": "视频脚本",
                    "func": "视频制作",
                    "description_en": "Marketing video script with motion transitions",
                    "description_zh": "营销视频脚本与动效转场",
                },
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # Full isolation: without these, the real refined catalog / custom-skills
    # leak in and outrank the fixture (observed 2026-12-03: swiftui-liquid-glass).
    empty_ref = tmp_path / "refined.json"
    empty_ref.write_text(json.dumps({"skills": []}), encoding="utf-8")
    (tmp_path / "empty").mkdir(exist_ok=True)
    (tmp_path / "empty_core").mkdir(exist_ok=True)
    env = {"AGENT_BILINGUAL_JSON": str(cat), "AGENT_REFINED_JSON": str(empty_ref),
           "AGENT_CUSTOM_SKILLS_DIR": str(tmp_path / "empty"),
           "AGENT_SKILLS_DIR": str(tmp_path / "empty_core"),
           # v10.4: hybrid recall auto-indexes into the vector DB; keep fixture
           # skills out of the real logs/skill_vectors.db.
           "AGENT_SKILL_VECTORS_DB": str(tmp_path / "vecs.db"),
        "AGENT_VECTOR_BACKEND": "builtin_ngram"}
    p = run_cli("skill", "recall", "液态玻璃 动效", "--domain", "web_3d", "--top", "5", env_override=env)
    assert p.returncode == 0, p.stderr
    cands = json.loads(p.stdout)["candidates"]
    assert cands and cands[0]["name"] == "glass-ui"


def test_v10_3_auto_find_fallback_to_github_when_no_local_match(tmp_path: Path):
    """When local 3-layer library has no match above min_score, auto-find triggers GitHub fallback."""
    empty_cat = tmp_path / "bilingual.json"
    empty_cat.write_text(json.dumps({"skills": []}), encoding="utf-8")
    empty_ref = tmp_path / "refined.json"
    empty_ref.write_text(json.dumps({"skills": []}), encoding="utf-8")
    (tmp_path / "empty").mkdir(exist_ok=True)
    (tmp_path / "empty_core").mkdir(exist_ok=True)
    env = {"AGENT_BILINGUAL_JSON": str(empty_cat), "AGENT_REFINED_JSON": str(empty_ref),
           "AGENT_CUSTOM_SKILLS_DIR": str(tmp_path / "empty"),
           "AGENT_SKILLS_DIR": str(tmp_path / "empty_core"),
           "AGENT_SKILL_VECTORS_DB": str(tmp_path / "vecs.db"),
        "AGENT_VECTOR_BACKEND": "builtin_ngram"}
    p = run_cli("skill", "auto-find", "zxq99-ultra-niche-quantum-compiler", "--min-score", "50", "--local-only", env_override=env)
    assert p.returncode == 0, p.stderr
    obj = json.loads(p.stdout)
    assert obj["fallback_to_github"] is True
    assert "github benchmark" in (obj["github_fallback_cmd"] or "")


def test_v10_3_orch_dispatch_specialists_autonomously_find_skills_and_read_direction(tmp_path: Path):
    """Each specialist in orch dispatch autonomously hunts its own skills & reads .muse-direction.md."""
    proj = tmp_path / "my_proj"
    proj.mkdir()
    (proj / ".muse-direction.md").write_text("# Locked Direction: Keep voiceover + subtitles\n", encoding="utf-8")

    p_pat = run_cli(
        "orch", "pattern", "v103-auto-sk",
        "--kind", "diamond",
        "--goal", "Build Python CLI tool with full tests",
        "--items", "Core Code Architecture,Pytest Verification",
    )
    assert p_pat.returncode == 0, p_pat.stderr

    # Dispatch wave 1 (spec)
    p_d1 = run_cli("orch", "dispatch", "v103-auto-sk", "--repo-dir", str(proj))
    assert p_d1.returncode == 0, p_d1.stderr
    d1 = json.loads(p_d1.stdout)
    assert d1["dispatched_count"] == 1
    brief = d1["dispatches"][0]["private_brief"]
    assert "Keep voiceover + subtitles" in (brief.get("locked_direction") or "")
    sk_pack = brief.get("auto_discovered_skills")
    assert sk_pack is not None and "selected" in sk_pack and "fallback_to_github" in sk_pack
