"""v10.5 tests: Read-Only Universal Memory Bridge & Zero-Overwrite Compatibility."""
from __future__ import annotations

import json
import os
import stat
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


def test_v10_5_memory_bridge_reads_existing_host_memory_without_modifying(tmp_path: Path):
    """Bridge reads user's existing read-only ~/MEMORY.md & ~/USER.md cleanly into memory context."""
    fake_home = tmp_path / "other_user_home"
    fake_home.mkdir()
    mem_md = fake_home / "MEMORY.md"
    user_md = fake_home / "USER.md"
    orig_mem = "# My Existing Memory\n- Prefer Rust and concise bullet replies.\n"
    orig_user = "# USER\n- Name: Alex\n"
    mem_md.write_text(orig_mem, encoding="utf-8")
    user_md.write_text(orig_user, encoding="utf-8")
    # Make files strictly read-only to prove zero write attempts
    os.chmod(mem_md, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    os.chmod(user_md, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    env = {
        "HOME": str(fake_home),
        "AGENT_MEMORY_DB": str(tmp_path / "mem.db"),
    }
    p_br = run_cli("memory", "bridge", env_override=env)
    assert p_br.returncode == 0, p_br.stderr
    br_obj = json.loads(p_br.stdout)
    assert br_obj["count"] == 2
    assert "Prefer Rust" in br_obj["bridge_text"]

    p_ctx = run_cli("memory", "context", "--limit", "5", env_override=env)
    assert p_ctx.returncode == 0, p_ctx.stderr
    ctx_obj = json.loads(p_ctx.stdout)
    assert "Prefer Rust" in ctx_obj["context_text"]
    assert "Alex" in ctx_obj["context_text"]

    # Verify original host files are 100% untouched
    assert mem_md.read_text(encoding="utf-8") == orig_mem
    assert user_md.read_text(encoding="utf-8") == orig_user


def test_v10_5_parallel_local_and_github_competitive_shortlist(tmp_path: Path, monkeypatch):
    """auto_discover_skills runs local + GitHub radar IN PARALLEL and returns a unified side-by-side shortlist."""
    sys.path.insert(0, str(PROJECT_ROOT))
    from app import skills as sk_mod

    cat = tmp_path / "bilingual.json"
    cat.write_text(
        json.dumps({
            "skills": [
                {
                    "id": "local-glass",
                    "name": "local-glass",
                    "category": "前端设计",
                    "func": "3D与动效",
                    "description_zh": "液态玻璃本地技能",
                    "description_en": "Liquid glass local skill",
                }
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_SKILL_VECTORS_DB", str(tmp_path / "vecs.db"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "mem.db"))
    # Local merge isolation: without these the real refined catalog (4k+
    # skills) leaks into the pool and hybrid recall re-embeds it with
    # fastembed into the tmp vector DB (observed hanging >5 min).
    empty_ref = tmp_path / "refined.json"
    empty_ref.write_text(json.dumps({"skills": []}), encoding="utf-8")
    monkeypatch.setenv("AGENT_REFINED_JSON", str(empty_ref))
    monkeypatch.setenv("AGENT_VECTOR_BACKEND", "builtin_ngram")

    # Mock external GitHub branch so test is 100% deterministic offline while exercising real ThreadPoolExecutor
    def fake_ext(raw, gq, *, limit=3, timeout=10, run_id=None):
        return (
            [{
                "source": "github_external",
                "full_name": "top-org/liquid-glass-pro",
                "stars": 12500,
                "description": "High-star Liquid Glass WebGL implementation",
                "url": "https://github.com/top-org/liquid-glass-pro",
                "inspect_cmd": "python3 -m app.cli github inspect top-org/liquid-glass-pro",
            }],
            None,
        )

    monkeypatch.setattr(sk_mod, "_discover_external_github_skills", fake_ext)

    res = sk_mod.auto_discover_skills(
        "液态玻璃",
        top_k=2,
        parallel=True,
        allow_external=True,
        custom_dir=tmp_path / "empty_loc",
        skills_dir=tmp_path / "empty_core",
        bilingual_path=cat,
        refined_path=empty_ref,
    )
    assert res["mode"] == "parallel_local_and_github"
    origins = {item["origin"] for item in res["unified_shortlist"]}
    assert origins == {"local", "github"}
    assert any(item["name"] == "top-org/liquid-glass-pro" for item in res["unified_shortlist"])
