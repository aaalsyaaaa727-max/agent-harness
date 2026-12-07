"""v6 Deep GitHub Repo Inspection & Frontier Tech Stack Blueprint tests."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import autopilot, github_skills as gh_mod  # noqa: E402


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_01_github_inspect_extracts_frontier_stack_and_src_modules():
    fake_pkg = json.dumps({
        "name": "spatial-studio",
        "dependencies": {
            "react": "^19.0.0",
            "three": "^0.170.0",
            "@react-three/fiber": "^9.0.0",
            "@react-three/drei": "^10.0.0",
            "idb": "^8.0.0",
            "zustand": "^5.0.0",
        },
        "devDependencies": {"typescript": "^5.6.0", "vite": "^6.0.0"},
        "scripts": {"dev": "vite", "build": "tsc && vite build"},
    })
    fake_readme = "# Spatial Studio\n\nPBR + HDRI + GLTF/GLB + Web Workers + IndexedDB architecture.\n"

    def fake_get_json(url: str, timeout: int = 15):
        if url.endswith("/repos/studio/spatial-3d"):
            return {
                "full_name": "studio/spatial-3d",
                "html_url": "https://github.com/studio/spatial-3d",
                "description": "Frontier 3D web editor with R3F, Drei, PBR, HDRI & IndexedDB",
                "stargazers_count": 3250,
                "language": "TypeScript",
                "topics": ["threejs", "react-three-fiber", "webgl", "pbr"],
            }
        if url.endswith("/repos/studio/spatial-3d/contents"):
            return [
                {"name": "src", "type": "dir"},
                {"name": "package.json", "type": "file"},
                {"name": "README.md", "type": "file"},
            ]
        if url.endswith("/repos/studio/spatial-3d/contents/src"):
            return [
                {"name": "scenes", "type": "dir"},
                {"name": "workers", "type": "dir"},
                {"name": "storage", "type": "dir"},
                {"name": "shaders", "type": "dir"},
            ]
        if url.endswith("/contents/package.json"):
            return {"type": "file", "encoding": "base64", "content": _b64(fake_pkg)}
        if url.endswith("/contents/README.md"):
            return {"type": "file", "encoding": "base64", "content": _b64(fake_readme)}
        raise gh_mod.GitHubSkillError("github_not_found", "not found")

    with mock.patch.object(gh_mod, "_http_get_json", side_effect=fake_get_json):
        info = gh_mod.inspect_github_repo("studio/spatial-3d")

    assert info["stars"] == 3250
    assert "@react-three/fiber" in info["tech_stack"]["dependencies"]
    assert "@react-three/drei" in info["tech_stack"]["dependencies"]
    assert "three" in info["tech_stack"]["dependencies"]
    assert "workers/" in info["module_structure"]["src"]
    assert "shaders/" in info["module_structure"]["src"]
    assert "IndexedDB" in info["readme_excerpt"]


def test_02_blueprint_renders_frontier_tech_stack_and_deep_github_refs(tmp_path: Path):
    pack = autopilot.autopilot_start("做一个支持 GLB 导入和 PBR 材质编辑的 3D 场景工作台")
    bp = autopilot.save_blueprint(
        pack["run_id"],
        {
            "flagship_strict": True,
            "deep_intent": "构建一个真正可用的浏览器端 3D 场景与 PBR 材质工作台，而非玩具 Demo。",
            "tech_stack_and_architecture": "React + TypeScript + Vite + Three.js + WebGL + React Three Fiber + Drei + GLTF/GLB + PBR + HDRI + Web Workers + IndexedDB",
            "github_deep_refs": [
                "studio/spatial-3d (★3250): 参考其 src/workers 异步解析 GLB 与 IndexedDB 场景快照结构",
                "pmndrs/drei (★8000+): 参考 Environment HDRI 与 OrbitControls/TransformControls 编排",
            ],
            "product_vision": "对标 Spline 与 Three.js Editor 的轻量化桌面级 3D 创作空间，支持拖拽 GLB 模型、实时 PBR/HDRI 调光与本地项目持久化。",
            "aesthetic_direction": "深邃中性工作室工作台配合精密属性面板，视口占比最大化，克制高对比度与平滑动效，不套廉价霓虹模板。",
            "interaction_choreography": "视口支持 Orbit/Transform 快捷键（G/R/S），Web Worker 异步解析大模型防卡顿，IndexedDB 自动存档与撤销重做。",
            "anti_slop_rules": ["拒绝单文件玩具 HTML", "拒绝主线程同步卡死解析", "拒绝硬编码假模型与占位按钮"],
            "self_prompt": (
                "你是资深 WebGL/3D 图形工程架构师，基于 React + TypeScript + Vite + R3F + Drei + Three.js 构建完整多文件工程。"
                "完整落地 GLTF/GLB 导入导出、PBR 材质参数实时调节、HDRI 环境光照、Web Workers 异步计算与 IndexedDB 项目持久化，交付前必须通过真实构建与独立挑刺官复核。"
            ),
        },
        output_dir=str(tmp_path),
    )
    md = Path(bp["markdown_path"]).read_text(encoding="utf-8")
    assert "前沿技术架构与工程栈" in md
    assert "React Three Fiber" in md
    assert "IndexedDB" in md
    assert "studio/spatial-3d" in md
