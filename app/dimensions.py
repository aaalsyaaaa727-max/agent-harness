"""Per-domain dimension checklists (v10.6).

Complex tasks search GitHub by fixed dimensions instead of a guessed
bottleneck. Reference = mechanism/effect; the user's own material,
characters and direction stay untouched.
"""
from __future__ import annotations

DOMAIN_DIMENSIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "video_media": (
        ("钩子脚本", "video hook script retention"),
        ("画面组件", "motion graphics components remotion"),
        ("动画转场", "video transition animation effects"),
        ("场景切换", "scene transition camera movement"),
        ("字幕对齐", "subtitle alignment whisper word timing"),
        ("配音", "text to speech voiceover"),
        ("留存节奏", "video retention pacing editing"),
    ),
    "web_3d": (
        ("材质感", "glassmorphism pbr material shader"),
        ("动效", "spring animation micro interaction"),
        ("空间场景", "threejs react three fiber scene"),
        ("组件系统", "design system components ui"),
    ),
    "web_frontend": (
        ("材质感", "glassmorphism css ui"),
        ("动效", "spring animation micro interaction"),
        ("组件系统", "react design system components"),
        ("布局", "responsive layout dashboard ui"),
    ),
    "design_ui": (
        ("材质感", "glassmorphism liquid glass ui"),
        ("动效", "motion design animation ui"),
        ("组件系统", "design system tokens components"),
    ),
    "backend_cli": (
        ("架构", "python cli agent workflow framework"),
        ("测试", "python testing pytest patterns"),
        ("性能", "python performance profiling"),
    ),
    "data_analytics": (
        ("数据管道", "python data pipeline analytics"),
        ("可视化", "data visualization dashboard"),
    ),
    "content_research": (
        ("调研", "research synthesis writing"),
        ("内容结构", "technical writing structure"),
    ),
}

_DEFAULT = (("成熟方案", "open source framework"),)


def dimension_checklist(domain: str | None) -> list[dict]:
    dims = DOMAIN_DIMENSIONS.get(domain or "", _DEFAULT)
    checklist = []
    for idx, (name, query) in enumerate(dims, start=1):
        slug = "-".join(query.lower().split()[:3])
        checklist.append({
            "id": f"{idx:02d}-{slug}",
            "dimension": name,
            "github_query": query,
            "status": "pending",
            "candidates": [],
        })
    return checklist
