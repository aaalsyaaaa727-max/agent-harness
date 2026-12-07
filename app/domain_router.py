"""Precision Domain Classifier & Auto-Router (v10.2).

Zero external dependencies (Python standard library only).
Combines 3 orthogonal signals to identify task domain with high precision:
1. Weighted multi-phrase text signals + explicit negation filtering ("不要做网页", "not a video")
2. Optional target-directory filesystem signals (package.json deps, .py/tests, .mp4, .csv/.ipynb)
3. Batch/multiplicity detection ("4 条", "批量", "10 篇") to choose optimal Universal DAG topology

Outputs exact evidence, confidence, ambiguity flag (honest when unclear), and
tailored downstream parameters for `github benchmark`, `skill recall`, `orch pattern`, and `verifier`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_NEG_WINDOW_RE = re.compile(
    r"(?:不要|不用|别做|不做|不是|无需|排除|不涉及|avoid|without|not\s+a|no\s+)[一-鿿A-Za-z0-9_\- ]{0,16}",
    re.IGNORECASE,
)
_BATCH_RE = re.compile(
    r"(?:批量|批处理|多条|多篇|同时出|一次出|batch|[2-9]\s*(?:条|篇|个版本|套|clips?|videos?|articles?)|\d{2,}\s*(?:条|篇|个))",
    re.IGNORECASE,
)

DOMAIN_PROFILES: dict[str, dict] = {
    "web_3d": {
        "label": "Web 3D / 图形着色器",
        "strong": [
            "three.js", "threejs", "webgl", "webgpu", "r3f", "react-three-fiber", "babylon",
            "shader", "glsl", "pbr", "hdri", "gltf", "glb", "draco", "3d 材质", "3d材质",
            "3d工作台", "3d 工作台", "3d场景", "3d 场景", "液态玻璃", "金属反射", "空间布局",
        ],
        "weak": ["3d", "模型预览", "渲染", "材质", "光照", "粒子", "相机", "mesh", "canvas"],
        "dag_kind": "diamond",
        "dag_items": ["3D Scene & Shaders", "UI Controls & Presets", "State & Performance"],
        "skill_query": "Three.js WebGL 3D 动效 材质",
        "github_query": "threejs react-three-fiber pbr workbench",
        "verifier_flags": ["--require-tests"],
        "needs_visual_see": True,
    },
    "web_frontend": {
        "label": "现代前端应用 / 仪表盘",
        "strong": [
            "react", "next.js", "nextjs", "vue", "svelte", "vite", "tailwind", "typescript",
            "网页应用", "前端页面", "落地页", "仪表盘", "看板", "dashboard", "landing page",
            "单页应用", "spa", "web app", "webapp", "浏览器工具", "番茄钟",
        ],
        "weak": ["前端", "网页", "html", "css", "页面", "组件", "响应式", "交互", "ui"],
        "dag_kind": "diamond",
        "dag_items": ["Layout & Design System", "Core Interactive Logic", "State & Verification"],
        "skill_query": "前端设计 React UI 交互 动效",
        "github_query": "react typescript vite dashboard ui",
        "verifier_flags": [],
        "needs_visual_see": True,
    },
    "backend_cli": {
        "label": "后端服务 / CLI / 智能体框架",
        "strong": [
            "cli", "fastapi", "flask", "django", "express", "microservices", "微服务",
            "sqlite", "postgres", "redis", "graphql", "rest api", "接口服务", "后端",
            "agent harness", "智能体框架", "工作流引擎", "重构", "pytest", "单元测试",
            "安装包", "脚本工具", "dag", "orchestrator",
        ],
        "weak": ["python", "golang", "rust", "api", "数据库", "脚本", "代码", "测试", "开源", "模块"],
        "dag_kind": "diamond",
        "dag_items": ["Core Engine & Schema", "CLI & Integration", "Tests & Verification"],
        "skill_query": "Python CLI 架构 测试 重构",
        "github_query": "python cli agent workflow framework",
        "verifier_flags": ["--require-tests"],
        "needs_visual_see": False,
    },
    "video_media": {
        "label": "视频制作 / 动画短片 / 音视频",
        "strong": [
            "短视频", "口播视频", "动画短片", "动漫短片", "剪辑", "成片", "出片", "配音",
            "字幕条", "分镜", "镜头", "ffmpeg", "ffprobe", "remotion", "moviepy", "seedance",
            "榜单视频", "解说视频", "宣传片", "音轨", "人声念稿", "无声动画",
        ],
        "weak": ["视频", "动画", "画面", "音效", "配乐", "时长", "竖屏", "mp4", "片头"],
        "dag_kind": "fanout",
        "dag_items": ["Clip 1", "Clip 2", "Clip 3", "Clip 4"],
        "skill_query": "视频制作 分镜 动效 剪辑 脚本",
        "github_query": "remotion programmatic video generation ffmpeg",
        "verifier_flags": ["--media"],
        "needs_visual_see": False,
    },
    "content_research": {
        "label": "深度研报 / 技术教程 / 自媒体内容",
        "strong": [
            "研报", "行业报告", "深度分析", "竞品分析", "完整教程", "操作指南", "白皮书",
            "公众号", "小红书", "文案", "长文", "技术博客", "选题", "策划案", "prd",
            "说明书", "readme", "对比评测",
        ],
        "weak": ["文章", "稿件", "内容", "教程", "总结", "大纲", "报告", "文档", "写作"],
        "dag_kind": "stage-gate",
        "dag_items": ["Research & Sources", "Structure & Outline", "Draft & Polish", "Fact-Check"],
        "skill_query": "深度分析 内容写作 教程 竞品调研",
        "github_query": "awesome technical writing research synthesis",
        "verifier_flags": [],
        "needs_visual_see": False,
    },
    "data_analytics": {
        "label": "数据分析 / ETL / 可视化",
        "strong": [
            "数据分析", "etl", "pandas", "duckdb", "parquet", "bi 看板", "回归分析",
            "财务模型", "指标体系", "清洗数据", "统计图表", "matplotlib", "echarts",
            "csv 分析", "excel 分析", "数据管道",
        ],
        "weak": ["数据", "图表", "csv", "xlsx", "统计", "指标", "报表", "sql", "可视化"],
        "dag_kind": "stage-gate",
        "dag_items": ["Ingest & Clean", "Aggregate & Model", "Charts & Report", "Validate Numbers"],
        "skill_query": "数据分析 可视化 Python ETL 报表",
        "github_query": "python data pipeline analytics visualization",
        "verifier_flags": ["--require-tests"],
        "needs_visual_see": False,
    },
    "design_ui": {
        "label": "界面视觉 / 设计系统 / 品牌动效",
        "strong": [
            "设计系统", "design system", "design token", "视觉规范", "排版规范", "配色方案",
            "动效库", "微交互", "手势动效", "海报设计", "品牌规范", "figma", "ui/ux",
            "反ai味", "高级感页面",
        ],
        "weak": ["设计", "配色", "字体", "图标", "视觉", "动效", "审美", "风格", "logo"],
        "dag_kind": "diamond",
        "dag_items": ["Visual Tokens & Type", "Component States", "Motion & Polish"],
        "skill_query": "UI设计 视觉规范 动效 排版",
        "github_query": "design system tokens motion ui components",
        "verifier_flags": [],
        "needs_visual_see": True,
    },
}


def _strip_negated_spans(text: str) -> tuple[str, list[str]]:
    negated = [m.group(0) for m in _NEG_WINDOW_RE.finditer(text)]
    cleaned = _NEG_WINDOW_RE.sub(" ", text)
    return cleaned, negated


def _scan_dir_signals(project_dir: str | Path | None) -> dict[str, tuple[float, list[str]]]:
    signals: dict[str, tuple[float, list[str]]] = {}
    if not project_dir:
        return signals
    root = Path(project_dir).expanduser()
    if not root.is_dir():
        return signals

    scores: dict[str, float] = {}
    ev: dict[str, list[str]] = {}

    def bump(dom: str, pts: float, reason: str) -> None:
        scores[dom] = scores.get(dom, 0.0) + pts
        ev.setdefault(dom, []).append(reason)

    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
            dep_names = {k.lower() for k in deps}
            if any(k in dep_names for k in ("three", "@react-three/fiber", "babylonjs")):
                bump("web_3d", 6.0, "fs:package.json(three/r3f/babylon)")
            if any(k in dep_names for k in ("remotion", "@remotion/cli")):
                bump("video_media", 6.0, "fs:package.json(remotion)")
            if any(k in dep_names for k in ("react", "vue", "svelte", "vite", "next")):
                bump("web_frontend", 4.0, "fs:package.json(react/vue/vite)")
        except Exception:
            pass

    if (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file() or (root / "tests").is_dir():
        bump("backend_cli", 3.5, "fs:python-project/tests")

    exts: dict[str, int] = {}
    for p in list(root.rglob("*"))[:400]:
        if p.is_file() and not any(x in p.parts for x in (".git", "node_modules", ".venv", "__pycache__")):
            ext = p.suffix.lower()
            exts[ext] = exts.get(ext, 0) + 1

    if exts.get(".mp4", 0) + exts.get(".mov", 0) + exts.get(".srt", 0) > 0:
        bump("video_media", 5.0, "fs:media-files(.mp4/.mov/.srt)")
    if exts.get(".glb", 0) + exts.get(".gltf", 0) + exts.get(".glsl", 0) > 0:
        bump("web_3d", 5.0, "fs:3d-assets(.glb/.gltf/.glsl)")
    if exts.get(".csv", 0) + exts.get(".parquet", 0) + exts.get(".ipynb", 0) > 0:
        bump("data_analytics", 4.0, "fs:data-files(.csv/.parquet/.ipynb)")
    if exts.get(".py", 0) >= 2:
        bump("backend_cli", 2.0, f"fs:{exts['.py']}-py-files")
    if exts.get(".tsx", 0) + exts.get(".jsx", 0) + exts.get(".html", 0) >= 1:
        bump("web_frontend", 2.0, "fs:web-files(.tsx/.jsx/.html)")

    for dom, sc in scores.items():
        signals[dom] = (sc, ev.get(dom, []))
    return signals


def classify_domain(task: str, *, project_dir: str | Path | None = None) -> dict:
    """Classify task domain with evidence, confidence, ambiguity detection & downstream routing."""
    raw = (task or "").strip()
    cleaned, negated_spans = _strip_negated_spans(raw)
    low = cleaned.lower()

    fs_signals = _scan_dir_signals(project_dir)
    scored: list[tuple[float, str, list[str]]] = []

    for dom, cfg in DOMAIN_PROFILES.items():
        pts = 0.0
        evidence: list[str] = []
        for kw in cfg["strong"]:
            if kw.lower() in low:
                pts += 4.0
                evidence.append(f"strong:{kw}")
        for kw in cfg["weak"]:
            if kw.lower() in low:
                pts += 1.5
                evidence.append(f"weak:{kw}")
        if dom in fs_signals:
            fpts, fev = fs_signals[dom]
            pts += fpts
            evidence.extend(fev)
        if pts > 0:
            scored.append((pts, dom, evidence))

    scored.sort(key=lambda x: (-x[0], x[1]))
    is_batch = bool(_BATCH_RE.search(raw))

    if not scored:
        return {
            "primary_domain": "general_mixed",
            "label": "通用 / 待明确领域",
            "secondary_domains": [],
            "confidence": 0.0,
            "ambiguous": True,
            "is_batch": is_batch,
            "evidence": [],
            "negated_spans": negated_spans,
            "recommended_dag_kind": "fanout" if is_batch else "stage-gate",
            "recommended_dag_items": ["Clarify Requirements", "Execute Core Work", "Verify & Deliver"],
            "recommended_skill_query": raw[:80],
            "recommended_github_query": raw[:80],
            "recommended_verifier_flags": [],
            "needs_visual_see": False,
        }

    top_score, top_dom, top_ev = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    total_top2 = top_score + second_score
    margin_ratio = (top_score - second_score) / max(top_score, 1.0)
    confidence = round(min(0.99, (top_score / (top_score + 4.0)) * (0.65 + 0.35 * margin_ratio)), 2)

    # Secondary domains that are genuinely significant (>= 50% of top score and >= 3.0 pts)
    secondary = [d for s, d, _ in scored[1:3] if s >= 3.0 and s >= top_score * 0.5]
    # Ambiguous if top score is weak (< 3.0) or top-2 are nearly tied without a clear primary
    ambiguous = bool(top_score < 3.0 or (len(scored) > 1 and second_score >= top_score * 0.88 and top_score < 6.0))

    prof = DOMAIN_PROFILES[top_dom]
    dag_kind = "fanout" if is_batch else prof["dag_kind"]
    verifier_flags = list(prof["verifier_flags"])
    if "video_media" in secondary and "--media" not in verifier_flags:
        verifier_flags.append("--media")

    return {
        "primary_domain": top_dom,
        "label": prof["label"],
        "secondary_domains": secondary,
        "confidence": confidence,
        "ambiguous": ambiguous,
        "is_batch": is_batch,
        "score_breakdown": [{"domain": d, "score": round(s, 2), "evidence": e[:6]} for s, d, e in scored[:3]],
        "evidence": top_ev[:8],
        "negated_spans": negated_spans,
        "recommended_dag_kind": dag_kind,
        "recommended_dag_items": prof["dag_items"],
        "recommended_skill_query": prof["skill_query"],
        "recommended_github_query": prof["github_query"],
        "recommended_verifier_flags": verifier_flags,
        "needs_visual_see": bool(prof["needs_visual_see"] or any(DOMAIN_PROFILES[d]["needs_visual_see"] for d in secondary)),
    }
