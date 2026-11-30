"""Three-layer skill discovery tests (2026-11-30).

Layer A: agent-harness/skills/ (core), Layer B: custom-skills/ (local),
Layer C: github-skills/ catalog — bilingual JSON overlaid with the
refined JSON. Field structure used here is the real one, verified
against the files (not guessed):
  bilingual `skills[]`: id, name, description, description_en,
    description_zh, category, func, source, prompt, status
  refined `skills[]`: same ids + description_en_refined,
    description_en_restored, description_zh_refined, keywords,
    category_refined, subcategory, disk_path, directly_usable,
    duplicate_of / duplicate_group / duplicate_action, truncated.

Most tests call app.skills directly against small tmp fixtures so
they stay fast; the last test drives the real CLI with env overrides
(AGENT_SKILLS_DIR / AGENT_CUSTOM_SKILLS_DIR / AGENT_BILINGUAL_JSON /
AGENT_REFINED_JSON) pointing at the same fixtures.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
sys.path.insert(0, str(ROOT))

from app import skills as skills_mod  # noqa: E402


def _write_skill(base: Path, name: str, body: str) -> None:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(body, encoding="utf-8")


@pytest.fixture()
def layers(tmp_path: Path):
    core = tmp_path / "skills"
    local = tmp_path / "custom-skills"
    core.mkdir()
    local.mkdir()
    _write_skill(core, "core-analyser",
                 "# core-analyser\n\nTrigger: 复杂问题需要拆解分析时使用。\n\nSECRET_CORE_BODY\n")
    _write_skill(core, "shared-skill",
                 "# shared-skill\n\nTrigger: 核心层共享技能。\n\nSECRET_CORE_SHARED\n")
    _write_skill(local, "shared-skill",
                 "# shared-skill\n\nTrigger: 本地层共享技能。\n\nSECRET_LOCAL_SHARED\n")
    _write_skill(local, "local-writer",
                 "---\nname: local-writer\ndescription: \"本地长文写作技能，撰写长文并润色内容。\"\n---\n\n"
                 "# local-writer\n\nSECRET_LOCAL_BODY\n")

    bilingual = {
        "total": 2,
        "skills": [
            {"id": "long-form-writer", "name": "long-form-writer",
             "description": "Write long-form articles with sourced facts.",
             "description_en": "Write long-form articles with sourced facts.",
             "description_zh": "撰写长文，引用有来源的事实，并做针对性润色。",
             "category": "自媒体", "func": "写作",
             "source": "test/long-form", "prompt": "请用 long-form-writer 帮我写长文",
             "status": "direct"},
            {"id": "react-motion", "name": "react-motion",
             "description": "React animation with Framer Motion.",
             "description_en": "React animation with Framer Motion.",
             "description_zh": "前端 React 动效，用 Framer Motion 实现动画。",
             "category": "前端设计", "func": "3D与动效",
             "source": "test/react-motion", "prompt": "请用 react-motion 做动效",
             "status": "direct"},
        ],
    }
    refined = {
        "total": 2,
        "skills": [
            {"id": "long-form-writer", "name": "long-form-writer",
             "description": "Write long-form articles with sourced facts.",
             "description_en": "Write long-form articles with sourced facts.",
             "description_zh": "撰写长文，引用有来源的事实，并做针对性润色。",
             "description_en_refined": "Write long-form articles with sourced facts. SECRET_REFINED_BODY",
             "description_en_restored": "Write long-form articles with sourced facts. SECRET_REFINED_BODY",
             "description_zh_refined": "撰写长文，引用有来源的事实，并做针对性润色。",
             "category": "自媒体", "category_refined": "自媒体",
             "func": "写作", "source": "test/long-form",
             "keywords": ["长文", "写作", "润色"], "disk_path": "",
             "directly_usable": True, "status": "direct"},
            {"id": "react-motion", "name": "react-motion",
             "description": "React animation with Framer Motion.",
             "description_en": "React animation with Framer Motion.",
             "description_zh": "前端 React 动效，用 Framer Motion 实现动画。",
             "description_en_refined": "React animation with Framer Motion. SECRET_REFINED_MOTION",
             "description_zh_refined": "前端 React 动效，用 Framer Motion 实现动画。",
             "category": "前端设计", "category_refined": "前端设计",
             "func": "3D与动效", "source": "test/react-motion",
             "keywords": ["前端", "React", "动效"], "disk_path": "",
             "directly_usable": True, "status": "direct"},
        ],
    }
    bi_path = tmp_path / "bilingual.json"
    ref_path = tmp_path / "refined.json"
    bi_path.write_text(json.dumps(bilingual, ensure_ascii=False), encoding="utf-8")
    ref_path.write_text(json.dumps(refined, ensure_ascii=False), encoding="utf-8")
    return {"core": core, "local": local, "bi": bi_path, "ref": ref_path}


def _find(layers, query, **kw):
    return skills_mod.find_skills(
        query, skills_dir=layers["core"], custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"], **kw)


def test_01_find_crosses_three_layers(layers):
    results = _find(layers, "长文写作 内容润色", top=10)
    assert results, "expected matches across layers"
    assert len(results) <= 10
    names = [r["name"] for r in results]
    assert "long-form-writer" in names  # Layer C catalog
    assert "local-writer" in names      # Layer B local
    # Summaries only: no SKILL.md body may leak through find.
    blob = json.dumps(results, ensure_ascii=False)
    assert "SECRET_CORE_BODY" not in blob
    assert "SECRET_LOCAL_BODY" not in blob
    assert "SECRET_REFINED_BODY" not in blob
    for r in results:
        assert set(r) >= {"layer", "name", "usage", "path", "score"}
        assert r["layer"] in ("core", "local", "catalog")
        assert r["score"] > 0


def test_02_chinese_query_hits_bilingual_catalog(layers):
    results = _find(layers, "前端 React 动效", top=5)
    assert results
    assert results[0]["name"] == "react-motion"
    assert results[0]["layer"] == "catalog"
    assert "前端" in results[0]["usage"] or "React" in results[0]["usage"]
    # The same Chinese query must also hit via the English synonym:
    # 长文 (long-form) finds the catalog long-form writer.
    results = _find(layers, "长文", top=5)
    assert any(r["name"] == "long-form-writer" for r in results)


def test_03_find_layer_filter_and_top(layers):
    local_only = _find(layers, "长文写作", top=10, layer="local")
    assert local_only
    assert all(r["layer"] in ("core", "local") for r in local_only)
    assert all(r["name"] != "long-form-writer" for r in local_only)
    catalog_only = _find(layers, "长文写作", top=10, layer="catalog")
    assert all(r["layer"] == "catalog" for r in catalog_only)
    assert len(_find(layers, "长文写作", top=1)) == 1
    assert _find(layers, "") == []
    with pytest.raises(skills_mod.SkillError):
        _find(layers, "长文", layer="nope")


def test_04_load_priority_a_then_b_then_c(layers):
    # Same name in A and B: A wins.
    skill = skills_mod.load_skill(
        "shared-skill", skills_dir=layers["core"], custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert skill["layer"] == "core"
    assert "SECRET_CORE_SHARED" in skill["content"]
    # Local-only skill: full body from custom-skills.
    skill = skills_mod.load_skill(
        "local-writer", skills_dir=layers["core"], custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert skill["layer"] == "local"
    assert "SECRET_LOCAL_BODY" in skill["content"]
    # Catalog-only skill: refined full English text + Chinese intro.
    skill = skills_mod.load_skill(
        "long-form-writer", skills_dir=layers["core"], custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert skill["layer"] == "catalog"
    assert "SECRET_REFINED_BODY" in skill["content"]
    assert "撰写长文" in skill["content"]
    # Unknown and traversal both fail, never leak a path.
    with pytest.raises(skills_mod.SkillError) as exc:
        skills_mod.load_skill("no-such-skill", skills_dir=layers["core"],
                              custom_dir=layers["local"],
                              bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert exc.value.code == "skill_not_found"
    with pytest.raises(skills_mod.SkillError):
        skills_mod.load_skill("../memory", skills_dir=layers["core"],
                              custom_dir=layers["local"],
                              bilingual_path=layers["bi"], refined_path=layers["ref"])


def test_05_promote_writes_to_tmp_custom_dir(layers):
    out = skills_mod.promote_skill(
        "long-form-writer", custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert out["created"] is True
    target = layers["local"] / "long-form-writer" / "SKILL.md"
    assert target.is_file()
    assert "SECRET_REFINED_BODY" in target.read_text(encoding="utf-8")
    # Second promote is a no-op returning the existing path.
    out2 = skills_mod.promote_skill(
        "long-form-writer", custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert out2["created"] is False
    assert out2["path"] == "custom-skills/long-form-writer/SKILL.md"
    # Promoted skill is now loadable from Layer B.
    skill = skills_mod.load_skill(
        "long-form-writer", skills_dir=layers["core"], custom_dir=layers["local"],
        bilingual_path=layers["bi"], refined_path=layers["ref"])
    assert skill["layer"] == "local"
    with pytest.raises(skills_mod.SkillError):
        skills_mod.promote_skill("no-such-skill", custom_dir=layers["local"],
                                 bilingual_path=layers["bi"], refined_path=layers["ref"])
    with pytest.raises(skills_mod.SkillError):
        skills_mod.promote_skill("a/b", custom_dir=layers["local"],
                                 bilingual_path=layers["bi"], refined_path=layers["ref"])


def test_06_cli_find_load_promote_with_env(layers):
    env = {**os.environ,
           "AGENT_SKILLS_DIR": str(layers["core"]),
           "AGENT_CUSTOM_SKILLS_DIR": str(layers["local"]),
           "AGENT_BILINGUAL_JSON": str(layers["bi"]),
           "AGENT_REFINED_JSON": str(layers["ref"])}
    python = str(PY) if PY.exists() else sys.executable

    def run_cli(*argv):
        return subprocess.run([python, "-m", "app.cli", *argv], cwd=ROOT,
                              capture_output=True, text=True, timeout=120, env=env)

    proc = run_cli("skill", "find", "长文写作", "--top", "5")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = json.loads(proc.stdout.strip().splitlines()[-1])["results"]
    assert any(r["name"] == "long-form-writer" for r in found)

    proc = run_cli("skill", "load", "react-motion")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    skill = json.loads(proc.stdout.strip().splitlines()[-1])["skill"]
    assert skill["layer"] == "catalog"
    assert "SECRET_REFINED_MOTION" in skill["content"]

    proc = run_cli("skill", "promote", "react-motion")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    promoted = json.loads(proc.stdout.strip().splitlines()[-1])["promoted"]
    assert promoted["created"] is True
    assert (layers["local"] / "react-motion" / "SKILL.md").is_file()
