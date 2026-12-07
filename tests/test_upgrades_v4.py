"""v4 Deep-Think Blueprint, Two-Stage Semantic Recall & GitHub Mature Solution Scout tests."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import autopilot, github_skills as gh_mod, skills as skills_mod  # noqa: E402


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_01_skill_recall_wide_pool_for_llm_rerank(tmp_path: Path, monkeypatch):
    # v10.4: hybrid recall auto-indexes into the vector DB; isolate it.
    monkeypatch.setenv("AGENT_SKILL_VECTORS_DB", str(tmp_path / "vecs.db"))
    items = [
        {
            "id": f"ui-motion-{i}",
            "name": f"ui-motion-{i}",
            "description_zh_refined": f"前端交互动效与玻璃拟态设计方案 {i}",
            "description_en_refined": f"Frontend UI motion and glassmorphism pattern {i}",
            "category_refined": "前端设计",
            "func": "3D与动效",
            "keywords": ["前端", "动效", "glassmorphism", "motion"],
            "status": "direct",
        }
        for i in range(12)
    ]
    bi = tmp_path / "bi.json"
    ref = tmp_path / "ref.json"
    bi.write_text(json.dumps({"skills": items}, ensure_ascii=False), encoding="utf-8")
    ref.write_text(json.dumps({"skills": items}, ensure_ascii=False), encoding="utf-8")
    empty_local = tmp_path / "custom"
    empty_local.mkdir()

    res = skills_mod.recall_skills(
        ["前端玻璃拟态动效", "glassmorphism frontend motion"],
        top=25,
        skills_dir=ROOT / "skills",
        custom_dir=empty_local,
        bilingual_path=bi,
        refined_path=ref,
    )
    assert res["count"] >= 12
    assert "rerank_instruction" in res
    first = res["candidates"][0]
    assert "usage_zh" in first and "usage_en" in first and "category" in first


def test_02_github_scout_mature_solutions():
    readme_text = "# Awesome Dashboard\n\n## Architecture\nModular React + Zustand + Vite.\n"

    def fake_get_json(url: str, timeout: int = 15):
        if "/search/repositories" in url:
            assert "stars%3A%3E%3D100" in url or "stars:>=100" in url
            return {
                "items": [
                    {
                        "full_name": "acme/awesome-dashboard",
                        "name": "awesome-dashboard",
                        "html_url": "https://github.com/acme/awesome-dashboard",
                        "description": "Battle-tested modular analytics dashboard",
                        "stargazers_count": 4820,
                        "language": "TypeScript",
                        "topics": ["react", "dashboard", "tailwindcss"],
                        "updated_at": "2026-11-28T00:00:00Z",
                        "archived": False,
                    }
                ]
            }
        if url.endswith("/contents"):
            return [
                {"name": "src", "type": "dir"},
                {"name": "docs", "type": "dir"},
                {"name": "package.json", "type": "file"},
            ]
        if url.endswith("/contents/README.md"):
            return {"type": "file", "encoding": "base64", "content": _b64(readme_text)}
        raise gh_mod.GitHubSkillError("github_not_found", "not found")

    with mock.patch.object(gh_mod, "_http_get_json", side_effect=fake_get_json):
        res = gh_mod.scout_github_solutions("modular analytics dashboard react", min_stars=100, limit=3)

    assert res["count"] == 1
    sol = res["solutions"][0]
    assert sol["full_name"] == "acme/awesome-dashboard"
    assert sol["stars"] == 4820
    assert "src/" in sol["top_level_structure"]
    assert "Zustand" in sol["readme_excerpt"]


def test_03_github_discover_raw_query():
    captured_urls: list[str] = []

    def fake_get(url: str, timeout: int = 15):
        captured_urls.append(url)
        return {"items": []}

    with mock.patch.object(gh_mod, "_http_get_json", side_effect=fake_get):
        gh_mod.search_github_skills("threejs shader glassmorphism SKILL.md", min_stars=50, raw_query=True)

    assert len(captured_urls) == 1
    assert "glassmorphism" in captured_urls[0]


def test_04_autopilot_blueprint_persists_execution_prompt(tmp_path: Path):
    pack = autopilot.autopilot_start("做一个高质感产品落地页并带交互演示")
    run_id = pack["run_id"]
    assert len(pack["plan_steps"]) == 5

    bp = autopilot.save_blueprint(
        run_id,
        {
            "deep_intent": "交付一个达到上线水准的交互式产品落地页，而非普通模板页面。",
            "quality_bottlenecks": ["视觉平庸像默认 AI 模板", "移动端 390px 布局错位", "缺少真实交互反馈"],
            "self_prompt": "你是资深设计工程师，必须先定设计 Token 表、六态组件规范与 390px 响应式断点，严禁敷衍占位。",
            "skill_queries": ["高质感落地页 CSS 四层系统", "frontend landing page motion"],
            "github_queries": ["modern saas landing page tailwind framer motion"],
            "skill_rules": ["组件六态齐全", "390px 下无横向溢出", "WebGL 不可用自动降级 CSS 渐变"],
            "github_references": ["acme/awesome-landing (★4200): Bento Grid + 语义化 Token 结构"],
            "rubric": ["视觉与层次 30分", "交互完整性 25分", "移动端适配 25分", "技能铁律落实 20分"],
            "pass_score": 85,
        },
        output_dir=str(tmp_path),
    )
    md_path = Path(bp["markdown_path"])
    assert md_path.is_file()
    content = md_path.read_text(encoding="utf-8")
    assert "EXECUTION_PROMPT" in content
    assert "100 分质量验收标准" in content
    assert "低于 85 分必须自动返工精修" in content
    assert "acme/awesome-landing" in content
