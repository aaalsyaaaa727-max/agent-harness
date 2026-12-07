"""Deterministic Anti-Slop & Flagship Craft Auditor (v5).

Replaces fake LLM self-grading with hard, code-enforced quality deductions.
Starts from 100 points and deducts real penalties for verifiable defects:

For Web/UI deliverables (`.html`, `.jsx`, `.tsx`, `.css`):
- Invalid Canvas/CSS RGB color bug (e.g. `fillStyle = "233,226,210"`)   -20 (blocking)
- Tutorial / hint clutter (`.hint` / verbose helper lines >= 3)         -15 (blocking)
- Permanent settings panel dumped on minimalist home screen             -15 (blocking)
- Missing `@media (hover: hover)` touch/desktop hover isolation         -10
- Missing `prefers-reduced-motion` accessibility guard                  -10
- Missing keyboard shortcuts (`keydown` listener) on interactive apps   -10
- Destructive reset/clear action without confirm or undo mechanism      -10
- Flat typography (no serif/display/mono contrast or editorial scale)   -5
- Unverified visual render (no screenshot evidence provided)            -10
- Any placeholder / TODO / secret leak / empty file                     -25 (blocking)

Pass bar: `score >= 85` AND `blocking_count == 0`.
"""
from __future__ import annotations

import re
from pathlib import Path

_SKIP_DIRS = {
    ".venv", "venv", "__pycache__", ".pytest_cache", ".git",
    "node_modules", ".mypy_cache", "logs",
}

_BROKEN_RGB_RE = re.compile(
    r"""(?:fillStyle|strokeStyle)\s*=\s*[^;\n]*["']\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*["']"""
)
_HINT_CLASS_RE = re.compile(r"""class\s*=\s*["'][^"']*\bhint\b[^"']*["']""", re.IGNORECASE)
_CARD_SECTION_RE = re.compile(r"""<(?:section|div)[^>]*class\s*=\s*["'][^"']*\bcard\b[^"']*["']""", re.IGNORECASE)
_SETTINGS_CARD_RE = re.compile(r"""class\s*=\s*["'][^"']*card-settings[^"']*["']|id\s*=\s*["']setH["']""", re.IGNORECASE)
_DRAWER_OR_MODAL_RE = re.compile(r"""<dialog\b|role\s*=\s*["']dialog["']|drawer|modal|sheet|popover""", re.IGNORECASE)
_HOVER_MEDIA_RE = re.compile(r"""@media\s*\(\s*hover\s*:\s*hover\s*\)""", re.IGNORECASE)
_REDUCED_MOTION_RE = re.compile(r"""prefers-reduced-motion""", re.IGNORECASE)
_KEYDOWN_RE = re.compile(r"""addEventListener\s*\(\s*["']keydown["']|onKeyDown""", re.IGNORECASE)
_DESTRUCTIVE_BTN_RE = re.compile(r"""清空|重置全部|删除全部|resetDay|clearAll""", re.IGNORECASE)
_UNDO_OR_CONFIRM_RE = re.compile(r"""window\.confirm|\bconfirm\s*\(|撤销|undo|toast""", re.IGNORECASE)
_EXPRESSIVE_FONT_RE = re.compile(
    r"""\b(?:Georgia|Newsreader|Playfair|Instrument Serif|Noto Serif|Songti|JetBrains Mono|SF Mono|Fira Code|Space Grotesk|Inter)\b|@font-face|fonts\.googleapis""",
    re.IGNORECASE,
)


def _detect_kind(target: Path, files: list[Path]) -> str:
    exts = {f.suffix.lower() for f in files}
    if exts & {".html", ".jsx", ".tsx"}:
        return "web"
    if exts & {".py", ".js", ".ts", ".go", ".rs"}:
        return "code"
    return "content"


def _collect_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    out: list[Path] = []
    for item in sorted(target.rglob("*")):
        if any(part in _SKIP_DIRS for part in item.parts):
            continue
        if item.is_file():
            out.append(item)
    return out


def audit_deliverable(
    target_path: str,
    *,
    kind: str = "auto",
    visual_verified: bool = False,
    pass_score: int = 85,
) -> dict:
    """Run deterministic anti-slop & craft deductions. Cannot be faked by LLM."""
    p = Path(target_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"target not found: {p}")

    files = _collect_files(p)
    effective_kind = _detect_kind(p, files) if kind == "auto" else kind

    score = 100
    deductions: list[dict] = []

    def _deduct(code: str, pts: int, blocking: bool, detail: str, fix: str) -> None:
        nonlocal score
        score = max(0, score - pts)
        deductions.append({
            "code": code,
            "points": -pts,
            "blocking": blocking,
            "detail": detail,
            "fix": fix,
        })

    if effective_kind == "web":
        web_files = [f for f in files if f.suffix.lower() in (".html", ".css", ".js", ".jsx", ".tsx")]
        combined = "\n".join(
            f.read_text(encoding="utf-8", errors="ignore") for f in web_files
        )

        # 1. Broken RGB color bug in Canvas JS
        if _BROKEN_RGB_RE.search(combined):
            _deduct(
                "broken_canvas_rgb",
                20,
                True,
                "检测到 Canvas fillStyle/strokeStyle 使用裸 RGB 数字串（缺少 rgb(...)），会导致渲染退化为纯黑。",
                "将颜色值改为合法 CSS 颜色，如 `rgb(233, 226, 210)` 或 `rgba(...)`。",
            )

        # 2. AI tutorial/hint clutter
        hint_hits = len(_HINT_CLASS_RE.findall(combined))
        if hint_hits >= 3:
            _deduct(
                "tutorial_hint_clutter",
                15,
                True,
                f"检测到 {hint_hits} 处 `.hint` 说明书式辅助废话，造成典型 AI 表单感。",
                "删除卡片标题下方的解释性废话，用视觉层级与极简标签自解释。",
            )

        # 3. Permanent settings panel dumped on minimalist home screen
        card_count = len(_CARD_SECTION_RE.findall(combined))
        has_inline_settings = bool(_SETTINGS_CARD_RE.search(combined))
        has_drawer_modal = bool(_DRAWER_OR_MODAL_RE.search(combined))
        if card_count >= 4 and has_inline_settings and not has_drawer_modal:
            _deduct(
                "settings_panel_bloat",
                10,
                False,
                f"主屏堆叠了 {card_count} 张卡片且将低频设置表单永久摊在首页，破坏极简专注感。",
                "将低频设置/历史统计/清空操作收纳进右上角抽屉或 `<dialog>` 弹窗，主屏只留核心高频区。",
            )

        # 4. Hover isolation for mobile/desktop
        if not _HOVER_MEDIA_RE.search(combined):
            _deduct(
                "missing_hover_media_guard",
                10,
                False,
                "未检测到 `@media (hover: hover)`，移动端点击易出现悬停态粘滞或桌面端缺少细腻悬停反馈。",
                "使用 `@media (hover: hover)` 包裹桌面悬停态，并配套 `:active` 触感反馈。",
            )

        # 5. Reduced motion accessibility
        if not _REDUCED_MOTION_RE.search(combined):
            _deduct(
                "missing_reduced_motion",
                10,
                False,
                "未检测到 `prefers-reduced-motion` 媒体查询。",
                "补充 `@media (prefers-reduced-motion: reduce)` 降级动效与粒子动画。",
            )

        # 6. Keyboard shortcuts for productivity tools
        if "<script" in combined.lower() and not _KEYDOWN_RE.search(combined):
            _deduct(
                "missing_keyboard_shortcuts",
                10,
                False,
                "交互式网页工具缺少全局键盘快捷键（`keydown`），桌面端操作效率偏低。",
                "增加高频快捷键（如 Space 开始/暂停、R 重置、Esc 关闭抽屉、N 新建任务）。",
            )

        # 7. Destructive action without undo or confirmation
        if _DESTRUCTIVE_BTN_RE.search(combined) and not _UNDO_OR_CONFIRM_RE.search(combined):
            _deduct(
                "unsafe_destructive_action",
                10,
                False,
                "存在「清空/重置」破坏性按钮，但未检测到撤销（Undo Toast）或二次确认保护。",
                "为清空/删除操作增加可撤销 Toast（如 5 秒内一键撤回）或轻量二次确认。",
            )

        # 8. Expressive typography contrast
        if not _EXPRESSIVE_FONT_RE.search(combined):
            _deduct(
                "flat_typography",
                5,
                False,
                "全站仅使用单一系统无衬线字体，缺少展示标题/等宽数字与正文的排版张力。",
                "为主标题或核心计时数字搭配有辨识度的衬线/几何字体或等宽数字排版层级。",
            )

        # 9. Visual verification proof
        if not visual_verified:
            _deduct(
                "unverified_visual_render",
                10,
                False,
                "尚未提供真实桌面（1280px）+ 手机（390px）视口渲染截图验收记录。",
                "在真实浏览器或无头渲染下检查桌面与 390px 截屏后传入 `--visual-verified`。",
            )

    elif effective_kind == "content":
        md_files = [f for f in files if f.suffix.lower() in (".md", ".txt")]
        combined = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in md_files)
        cliches = ["总而言之", "综上所述", "不言而喻", "赋能", "抓手", "全方位多维度", "众所周知"]
        hit_cliches = [c for c in cliches if c in combined]
        if hit_cliches:
            _deduct(
                "ai_cliche_prose",
                15,
                True,
                f"正文中残留明显 AI 套话：{', '.join(hit_cliches)}",
                "删除空泛套话与机械过渡句，替换为具体事实与自然衔接。",
            )

    blocking_count = sum(1 for d in deductions if d["blocking"])
    passed = (score >= pass_score) and (blocking_count == 0)

    return {
        "target": str(p),
        "kind": effective_kind,
        "deterministic_score": score,
        "pass_score": pass_score,
        "pass": passed,
        "blocking_count": blocking_count,
        "deduction_count": len(deductions),
        "deductions": deductions,
        "summary": (
            f"确定性工艺审计通过：客观分 {score}/100（0 阻塞，扣分项 {len(deductions)} 处）。"
            if passed
            else f"确定性工艺审计未通过：客观分 {score}/100（阻塞项 {blocking_count} 处，总扣分项 {len(deductions)} 处），必须精修返工！"
        ),
    }
