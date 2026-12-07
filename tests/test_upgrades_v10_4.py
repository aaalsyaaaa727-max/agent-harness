"""v10.4 tests: Incremental Multilingual Vector Index, Hybrid RRF, Exact-Phrase Priority, External Radar."""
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


def test_v10_4_incremental_vector_index_and_hybrid_rrf(tmp_path: Path):
    """skill vector-index builds incremental SQLite vectors and skips unchanged skills on second run."""
    cat = tmp_path / "bilingual.json"
    cat.write_text(
        json.dumps({
            "skills": [
                {
                    "id": "liquid-glass-ui",
                    "name": "liquid-glass-ui",
                    "category": "前端设计",
                    "func": "3D与动效",
                    "description_en": "Apple Liquid Glass frosted glassmorphism UI effect",
                    "description_zh": "液态玻璃与毛玻璃高级界面效果",
                },
                {
                    "id": "generic-three-mat",
                    "name": "generic-three-mat",
                    "category": "3D与动效",
                    "func": "3D与动效",
                    "description_en": "Three.js PBR material and WebGL shader studio",
                    "description_zh": "Three.js 3D 材质与着色器基础",
                },
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    # Full isolation: without these, the real refined catalog / custom-skills
    # leak in and outrank the fixture (observed 2026-12-03 in v10.3 test).
    empty_ref = tmp_path / "refined.json"
    empty_ref.write_text(json.dumps({"skills": []}), encoding="utf-8")
    (tmp_path / "empty").mkdir(exist_ok=True)
    (tmp_path / "empty_core").mkdir(exist_ok=True)
    env = {
        "AGENT_BILINGUAL_JSON": str(cat),
        "AGENT_REFINED_JSON": str(empty_ref),
        "AGENT_CUSTOM_SKILLS_DIR": str(tmp_path / "empty"),
        "AGENT_SKILLS_DIR": str(tmp_path / "empty_core"),
        "AGENT_SKILL_VECTORS_DB": str(tmp_path / "vecs.db"),
        "AGENT_VECTOR_BACKEND": "builtin_ngram",
        "AGENT_MEMORY_DB": str(tmp_path / "mem.db"),
    }

    # 1. First index run embeds all skills
    p1 = run_cli("skill", "vector-index", "--backend", "builtin_ngram", env_override=env)
    assert p1.returncode == 0, p1.stderr
    o1 = json.loads(p1.stdout)
    assert o1["ok"] is True and o1["indexed"] >= 2

    # 2. Second index run skips unchanged skills (incremental!)
    p2 = run_cli("skill", "vector-index", "--backend", "builtin_ngram", env_override=env)
    assert p2.returncode == 0
    o2 = json.loads(p2.stdout)
    assert o2["indexed"] == 0 and o2["skipped"] >= 2

    # 3. Exact-phrase priority: '液态玻璃' MUST rank liquid-glass-ui #1 (NOT diluted by generic Three.js!)
    pf = run_cli("skill", "auto-find", "液态玻璃", "--top", "2", "--local-only", env_override=env)
    assert pf.returncode == 0, pf.stderr
    of = json.loads(pf.stdout)
    assert of["selected"] and of["selected"][0]["name"] == "liquid-glass-ui"
    assert of["local_confidence"] in ("high", "medium")


def test_v10_4_low_confidence_triggers_external_radar_signal(tmp_path: Path):
    """When local skills cannot cover a niche domain, local_confidence='low' and fallback_to_github=True."""
    empty_cat = tmp_path / "bilingual.json"
    empty_cat.write_text(json.dumps({"skills": []}), encoding="utf-8")
    empty_ref = tmp_path / "refined.json"
    empty_ref.write_text(json.dumps({"skills": []}), encoding="utf-8")
    (tmp_path / "empty").mkdir(exist_ok=True)
    (tmp_path / "empty_core").mkdir(exist_ok=True)
    env = {
        "AGENT_BILINGUAL_JSON": str(empty_cat),
        "AGENT_REFINED_JSON": str(empty_ref),
        "AGENT_CUSTOM_SKILLS_DIR": str(tmp_path / "empty"),
        "AGENT_SKILLS_DIR": str(tmp_path / "empty_core"),
        "AGENT_SKILL_VECTORS_DB": str(tmp_path / "vecs.db"),
        "AGENT_VECTOR_BACKEND": "builtin_ngram",
        "AGENT_MEMORY_DB": str(tmp_path / "mem.db"),
    }
    p = run_cli("skill", "auto-find", "zxq99-quantum-fpga-compiler", "--min-score", "40", "--local-only", env_override=env)
    assert p.returncode == 0, p.stderr
    obj = json.loads(p.stdout)
    assert obj["local_confidence"] == "low"
    assert obj["fallback_to_github"] is True
    assert "github benchmark" in (obj["github_fallback_cmd"] or "")


def test_v10_4_vector_db_migrates_to_composite_backend_key(tmp_path: Path):
    """Old schema (skill_key PK alone) migrates to (skill_key, backend), rows preserved."""
    import sqlite3
    import sys as _sys

    _sys.path.insert(0, str(PROJECT_ROOT))
    from app import vector_index as vec_mod

    db = tmp_path / "vecs.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """CREATE TABLE skill_vectors (
            skill_key TEXT PRIMARY KEY, name TEXT NOT NULL, layer TEXT NOT NULL,
            text_hash TEXT NOT NULL, backend TEXT NOT NULL, dim INTEGER NOT NULL,
            vector_blob BLOB NOT NULL)"""
    )
    conn.execute(
        "INSERT INTO skill_vectors VALUES ('catalog::demo','demo','catalog','abc','builtin_ngram',2,?)",
        (vec_mod._pack_vec([0.6, 0.8]),),
    )
    conn.commit()
    conn.close()

    pool = [{"layer": "catalog", "name": "demo", "category": "", "func": "", "_fields": {}}]
    res = vec_mod.index_skill_pool(pool, backend="builtin_ngram", db_path=db)
    assert res["indexed"] == 1  # hash differs from the seeded row, re-embedded

    conn = sqlite3.connect(str(db))
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='skill_vectors'"
    ).fetchone()[0]
    assert "PRIMARY KEY (skill_key, backend)" in sql
    # A second backend row for the same skill coexists instead of overwriting.
    conn.execute(
        "INSERT INTO skill_vectors VALUES ('catalog::demo','demo','catalog','abc','fastembed',2,?)",
        (vec_mod._pack_vec([0.6, 0.8]),),
    )
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM skill_vectors").fetchone()[0] == 2
    conn.close()
