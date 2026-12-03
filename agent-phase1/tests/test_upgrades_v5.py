"""v5 Flagship Blueprint, Anti-Slop Deterministic Auditor & Real Pomodoro Audit tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import autopilot, quality_audit  # noqa: E402


def test_01_flagship_blueprint_rejects_shallow_prompt():
    pack = autopilot.autopilot_start("做一个番茄钟网页")
    run_id = pack["run_id"]
    assert "flagship-craft" in pack["delivery_skills"]

    # Shallow generic prompt MUST be rejected when flagship_strict=True
    with pytest.raises(ValueError, match="flagship blueprint rejected"):
        autopilot.save_blueprint(
            run_id,
            {
                "flagship_strict": True,
                "deep_intent": "做一个番茄钟",
                "self_prompt": "做好看一点",
            },
        )


def test_02_flagship_blueprint_accepts_deep_creative_spec(tmp_path: Path):
    pack = autopilot.autopilot_start("做一个极简高质感番茄钟网页")
    run_id = pack["run_id"]

    bp = autopilot.save_blueprint(
        run_id,
        {
            "flagship_strict": True,
            "deep_intent": "为写代码与深度写作打造安静、无干扰的桌面/移动端专注空间，而不是堆满控件的后台面板。",
            "product_vision": "对标 Things 3 与 Pomotroid，核心标志性体验是一键沉浸专注模式与任务绑定番茄计数，让开始计时像翻开纸质笔记本一样自然。",
            "aesthetic_direction": "暖米白纸感表面配深墨绿主色与陶土橙强调色，展示数字采用 Georgia 衬线 + tabular-nums，正文用系统无衬线；严禁黑底荧光绿、紫蓝渐变与厚重五卡片表单脸。",
            "interaction_choreography": "主屏仅保留计时环与当下任务两区；时长设置与历史明细全部收纳进右上角滑出抽屉；桌面端支持 Space/R/N/Esc 快捷键；清空操作带 5 秒撤销 Toast。",
            "anti_slop_rules": [
                "严禁在卡片标题下写 .hint 说明书废话",
                "严禁把时长设置表单永久摊在首页",
                "严禁漏写 @media (hover: hover) 或 Canvas rgb() 语法错误",
            ],
            "self_prompt": (
                "你是资深独立产品设计工程师，正在打造一款能登上 Product Hunt 榜首的专注工具。"
                "先定义完整设计 Token 与明暗高对比度体系，主屏克制留白、低频设置进抽屉、零教程废话。"
                "计时器基于时间戳校时防后台漂移，支持每任务番茄计数、键盘快捷键与可撤销 Toast，交付前必须通过代码硬扣分审计与真实视口核查。"
            ),
            "skill_queries": ["高质感极简前端设计", "mobile touch target accessibility"],
            "github_queries": ["minimalist pomodoro timer react web"],
            "rubric": ["视觉与留白 30分", "交互与快捷键 25分", "反AI味与收纳 25分", "边界与无Bug 20分"],
            "pass_score": 85,
        },
        output_dir=str(tmp_path),
    )
    md = Path(bp["markdown_path"]).read_text(encoding="utf-8")
    assert "Signature Moment" in md
    assert "反 AI 味硬禁令" in md


def test_03_quality_audit_catches_ai_slop_and_passes_flagship_web(tmp_path: Path):
    # 1. Sloppy AI dashboard HTML (broken canvas RGB + 4 hints + inline settings + no shortcuts/undo)
    sloppy = tmp_path / "sloppy.html"
    sloppy.write_text(
        """<!doctype html><html><head><style>
        .card{border:1px solid #ccc} .hint{font-size:12px}
        </style></head><body>
        <section class="card"><p class="hint">h1</p></section>
        <section class="card"><p class="hint">h2</p></section>
        <section class="card"><p class="hint">h3</p></section>
        <section class="card card-settings"><h2 id="setH">设置</h2><p class="hint">h4</p><button id="resetDayBtn">清空今日记录</button></section>
        <script>
          ctx.fillStyle = dark ? "233,226,210" : "30,58,47";
        </script></body></html>""",
        encoding="utf-8",
    )
    bad = quality_audit.audit_deliverable(str(sloppy), kind="web")
    assert bad["pass"] is False
    assert bad["deterministic_score"] < 50
    codes = {d["code"] for d in bad["deductions"]}
    assert "broken_canvas_rgb" in codes
    assert "tutorial_hint_clutter" in codes
    assert "settings_panel_bloat" in codes
    assert "missing_hover_media_guard" in codes
    assert "missing_keyboard_shortcuts" in codes
    assert "unsafe_destructive_action" in codes

    # 2. High-craft flagship HTML passes cleanly (>=85, 0 blocking)
    craft = tmp_path / "flagship.html"
    craft.write_text(
        """<!doctype html><html><head><style>
        body{font-family:Georgia,serif}
        @media (hover: hover){ .btn:hover{opacity:.9} }
        @media (prefers-reduced-motion: reduce){ *{transition:none} }
        </style></head><body>
        <main><section class="card"><h1>Focus</h1></section></main>
        <dialog id="settingsModal"><button id="clearBtn">清空</button></dialog>
        <div id="undoToast">已清空 · 撤销</div>
        <script>
          document.addEventListener("keydown", (e) => { if(e.code==="Space") e.preventDefault(); });
          ctx.fillStyle = "rgb(233,226,210)";
        </script></body></html>""",
        encoding="utf-8",
    )
    good = quality_audit.audit_deliverable(str(craft), kind="web", visual_verified=True)
    assert good["pass"] is True
    assert good["deterministic_score"] == 100
    assert good["blocking_count"] == 0
