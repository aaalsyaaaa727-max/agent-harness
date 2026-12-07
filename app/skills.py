"""Progressive skill loading & smart multi-angle picker (strategy §8, v3).

v3 upgrades for Muse:
- Single-pass pooled candidate loading in `pick_skills()`: loads Layer A/B/C
  ONCE per pick instead of 3x across 3 angles (cuts `autopilot start` from
  ~10.4s down to ~1.5-2s on 4,333 local + 4,091 catalog skills).
- Local IDF (Inverse Document Frequency) weighting + expanded generic-verb
  stopwords (`推荐`, `整理`, `处理`, `生成`, `优化`, `提升`, `随便`, `看看`...)
  + domain-specificity gate so generic words never hijack Top-3 on a 4,091+
  skill catalog.
- Negation-aware query parsing ("不要/不用/排除/without...") + negative-domain
  disambiguation (hot-topic/realtime news vs data science/ML).
- Layer B disk index cache (`logs/skill_local_index.json`) + `skill reindex`.
- Layer C duplicate handling + isolated `direct-use-index.json` resolution.
- Cross-layer `load_ref()` (Layer A -> Layer B) + feedback closed loop.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

from . import memory as memory_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = PROJECT_ROOT.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
CUSTOM_SKILLS_DIR = (PROJECT_ROOT / "custom-skills") if (PROJECT_ROOT / "custom-skills").exists() else (WORKSPACE_ROOT / "custom-skills")
GITHUB_SKILLS_DIR = WORKSPACE_ROOT / "github-skills"
BILINGUAL_JSON = GITHUB_SKILLS_DIR / "muse-usable-skills-20261126-v2-bilingual.json"
REFINED_JSON = GITHUB_SKILLS_DIR / "refined-20261130" / "refined-skills.json"
DIRECT_INDEX_JSON = GITHUB_SKILLS_DIR / "refined-20261130" / "direct-use-index.json"
LOCAL_INDEX_CACHE = PROJECT_ROOT / "logs" / "skill_local_index.json"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PROMOTE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TRIGGER_RE = re.compile(r"^trigger:\s*(.+)$", re.IGNORECASE)
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_DESC_RE = re.compile(r"^description:\s*[\"']?(.*?)[\"']?\s*$", re.MULTILINE)
_EN_WORD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# Stopwords filtered from query tokens to avoid noisy partial matches.
_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "your",
    "help", "make", "need", "want", "please", "use", "using", "about",
    "recommend", "suggest", "best", "good", "some", "how",
    "帮我", "一下", "做一个", "做个", "一个", "如何", "怎么", "什么", "给我",
    "我想", "需要", "可以", "进行", "以及", "关于", "目前", "现在", "今天",
    "最新", "整理", "一下吧", "这个", "那个", "一些", "有关", "方面",
    # v3 additions based on live 4,091-catalog false-positive telemetry
    "推荐", "随便", "看看", "两个", "几个", "好呢", "吃什么", "晚饭", "午饭",
    "早饭", "处理", "生成", "优化", "提升", "加强", "改进", "完成", "实现",
}

# Generic action verbs that may appear in many skills (downweighted by IDF
# and cannot alone pass the domain-specificity gate).
_GENERIC_VERBS = {
    "write", "create", "build", "make", "generate", "improve", "optimize",
    "update", "check", "run", "auto", "tool", "helper", "assistant",
}

_ZH_EN: dict[str, list[str]] = {
    "长文": ["long-form", "longform", "long form", "article", "writing"],
    "长篇": ["long-form", "longform", "long form", "article", "guide"],
    "写作": ["writing", "writer", "write"],
    "撰写": ["writing", "writer", "write", "draft"],
    "编辑": ["editing", "edit"],
    "润色": ["polish", "polishing", "editing", "edit", "rewrite"],
    "内容": ["content"],
    "前端": ["frontend", "front-end", "front end", "ui"],
    "动效": ["animation", "motion", "animated"],
    "动画": ["animation", "animated"],
    "视频": ["video"],
    "设计": ["design"],
    "架构": ["architecture", "architect"],
    "自动化": ["automation", "automate", "automated"],
    "全自动": ["automation", "autonomous", "workflow", "pipeline"],
    "测试": ["testing", "test", "pytest"],
    "部署": ["deploy", "deployment"],
    "数据": ["data", "analytics"],
    "营销": ["marketing"],
    "文案": ["copywriting", "copy"],
    "剪辑": ["editing", "video editing"],
    "编程": ["programming", "coding", "code"],
    "开发": ["development", "developer", "dev"],
    "后端": ["backend", "back-end"],
    "数据库": ["database", "sql", "sqlite"],
    "搜索": ["search", "seo"],
    "增长": ["growth"],
    "运营": ["operations", "marketing"],
    "产品": ["product"],
    "文档": ["documentation", "docs"],
    "决策": ["decision"],
    "分析": ["analysis", "analytics"],
    "排障": ["debugging", "troubleshooting"],
    "代码": ["code", "coding"],
    "界面": ["ui", "interface"],
    "组件": ["component"],
    "响应式": ["responsive"],
    "性能": ["performance"],
    "安全": ["security"],
    "工作流": ["workflow", "pipeline"],
    "智能体": ["agent", "agents"],
    "提示词": ["prompt"],
    "图片": ["image"],
    "音频": ["audio", "music"],
    "播客": ["podcast"],
    "电商": ["ecommerce", "e-commerce"],
    "游戏": ["game"],
    "移动": ["mobile"],
    "网页": ["web", "website", "html"],
    "文章": ["article", "writing"],
    "脚本": ["script", "scripting"],
    "图表": ["diagram", "chart"],
    "翻译": ["translation", "translate"],
    "热点": ["trending", "news", "hot-topics", "realtime", "digest"],
    "实时": ["realtime", "real-time", "live", "news", "monitoring"],
    "新闻": ["news", "briefing", "digest", "rss"],
    "资讯": ["news", "digest", "briefing", "trends"],
    "爬虫": ["scraper", "scraping", "crawler", "crawl"],
    "抓取": ["scraper", "scraping", "fetch", "extract"],
    "表格": ["spreadsheet", "excel", "csv", "xlsx"],
    "幻灯片": ["slides", "presentation", "pptx", "deck"],
    "演示": ["presentation", "slides", "deck"],
    "社媒": ["social-media", "social", "xiaohongshu", "twitter"],
    "小红书": ["xiaohongshu", "rednote", "social-media", "copywriting"],
    "公众号": ["wechat", "article", "long-form", "writing"],
    "落地页": ["landing-page", "landing", "website", "frontend"],
    "空间": ["space", "3d", "threejs", "webgl"],
    "评审": ["review", "reviewer", "audit", "critique"],
    "审查": ["review", "audit", "code-review"],
    "云盘": ["gdrive", "google-drive", "drive", "upload"],
    "报告": ["report", "briefing", "summary", "analysis"],
}

_ZH_SYNONYMS: dict[str, list[str]] = {
    "写作": ["撰写"],
    "长文": ["长篇"],
    "润色": ["打磨", "编辑", "修订"],
    "内容": ["文案", "文章"],
    "动效": ["动画"],
    "动画": ["动效"],
    "前端": ["前台"],
    "热点": ["新闻", "资讯", "趋势"],
    "排障": ["调试", "报错"],
    "评审": ["审查", "复核"],
    "全自动": ["自动化", "流水线"],
}

_EN_ZH: dict[str, list[str]] = {}
for _zh, _ens in _ZH_EN.items():
    for _en in _ens:
        _EN_ZH.setdefault(_en, []).append(_zh)
_EN_ZH.update({
    "react": ["前端", "组件"],
    "python": ["自动化", "编程", "开发"],
    "long-form": ["长文"],
    "frontend": ["前端"],
    "animation": ["动效", "动画"],
    "threejs": ["空间", "动效", "前端"],
    "webgl": ["空间", "动效", "前端"],
})

_MISALIGNMENT_RULES = [
    {
        "name": "realtime_news_vs_data_science",
        "query_triggers": {"热点", "新闻", "实时", "资讯", "热搜", "trending", "news", "realtime", "headline"},
        "query_allows": {"建模", "机器学习", "统计", "回归", "sql", "pandas", "matplotlib", "machine-learning", "data-science", "ml", "dataset", "kaggle"},
        "candidate_penalize": {"data-scientist", "data-science", "machine-learning", "ml-engineer", "kaggle", "deep-learning", "数据科学"},
        "penalty_factor": 0.25,
    },
]

_FIELD_WEIGHTS = {
    "name": 10.0,
    "keywords": 8.0,
    "trigger": 6.0,
    "category": 6.0,
    "usage_zh": 5.0,
    "description": 2.0,
    "description_en": 2.0,
    "source": 1.0,
}
_LAYER_PRIORITY = {"core": 0, "local": 1, "catalog": 2}


class SkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _auto_detect_catalog_files(catalog_dir: Path) -> tuple[Path, Path]:
    bi = BILINGUAL_JSON
    ref = REFINED_JSON
    if catalog_dir.is_dir():
        bi_matches = sorted(catalog_dir.glob("*bilingual*.json"))
        if bi_matches:
            bi = bi_matches[-1]
        else:
            any_json = sorted(catalog_dir.glob("*.json"))
            if any_json:
                bi = any_json[-1]
        ref_matches = sorted(catalog_dir.glob("refined*/refined-skills.json"))
        if ref_matches:
            ref = ref_matches[-1]
    return bi, ref


def _resolve_paths(
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> tuple[Path, Path, Path, Path]:
    env_custom = (
        os.environ.get("AGENT_CUSTOM_SKILLS_DIR")
        or os.environ.get("MUSE_CUSTOM_SKILLS_DIR")
        or ""
    ).strip()
    env_catalog_dir = os.environ.get("MUSE_CATALOG_SKILLS_DIR", "").strip()
    auto_bi, auto_ref = (
        _auto_detect_catalog_files(Path(env_catalog_dir).expanduser())
        if env_catalog_dir
        else (BILINGUAL_JSON, REFINED_JSON)
    )
    return (
        Path(skills_dir) if skills_dir is not None
        else Path(os.environ.get("AGENT_SKILLS_DIR", SKILLS_DIR)),
        Path(custom_dir) if custom_dir is not None
        else (Path(env_custom).expanduser() if env_custom else CUSTOM_SKILLS_DIR),
        Path(bilingual_path) if bilingual_path is not None
        else Path(os.environ.get("AGENT_BILINGUAL_JSON", auto_bi)),
        Path(refined_path) if refined_path is not None
        else Path(os.environ.get("AGENT_REFINED_JSON", auto_ref)),
    )


def _strip_frontmatter(text: str) -> tuple[str, str]:
    m = _FRONTMATTER_RE.match(text)
    if m:
        return m.group(1), text[m.end():]
    return "", text


def _parse_trigger_line(text: str) -> str:
    _, body = _strip_frontmatter(text)
    for line in body.splitlines():
        m = _TRIGGER_RE.match(line.strip())
        if m:
            return m.group(1).strip()
    return ""


def _parse_trigger(text: str) -> str:
    _, body = _strip_frontmatter(text)
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m = _TRIGGER_RE.match(stripped)
        if m:
            return m.group(1).strip()
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:200]
    return ""


def _parse_summary(text: str) -> str:
    frontmatter, body = _strip_frontmatter(text)
    if frontmatter:
        m = _DESC_RE.search(frontmatter)
        if m:
            val = m.group(1).strip()
            if val and val not in (">", ">-", ">+", "|", "|-", "|+"):
                return val[:120]
    trigger = _parse_trigger(text)
    if trigger:
        return trigger[:120]
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:120]
    return ""


def _read_skill_file(name: str, skills_dir: Path = SKILLS_DIR) -> tuple[str, str]:
    if not (_NAME_RE.match(name) or _PROMOTE_NAME_RE.match(name)):
        raise SkillError("invalid_skill_name", f"invalid skill name: {name!r}")
    base = Path(skills_dir).resolve()
    path = (base / name / "SKILL.md").resolve()
    if path.parent != base / name or not path.is_file():
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    return name, path.read_text(encoding="utf-8", errors="ignore")


def list_skills(skills_dir: Path = SKILLS_DIR) -> list[dict]:
    base = Path(skills_dir)
    if not base.is_dir():
        return []
    results: list[dict] = []
    for sub in sorted(base.iterdir()):
        skill_file = sub / "SKILL.md"
        if sub.is_dir() and _NAME_RE.match(sub.name) and skill_file.is_file():
            text = skill_file.read_text(encoding="utf-8")
            results.append({"name": sub.name, "trigger": _parse_trigger(text)})
    return results


def _index_cache_path() -> Path:
    raw = os.environ.get("AGENT_SKILL_INDEX_CACHE", "").strip()
    return Path(raw).expanduser() if raw else LOCAL_INDEX_CACHE


def _dir_fingerprint(base: Path) -> str:
    try:
        st = base.stat()
        count = sum(1 for p in base.iterdir() if p.is_dir())
        return f"{base.resolve()}|{count}|{st.st_mtime_ns}"
    except OSError:
        return f"{base}|missing"


def _scan_local_dir(base: Path, layer: str, use_cache: bool = True) -> list[dict]:
    base = Path(base)
    if not base.is_dir():
        return []

    cache_path = _index_cache_path()
    fp = _dir_fingerprint(base) if (layer == "local" and use_cache) else ""
    if layer == "local" and use_cache and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fp and isinstance(cached.get("items"), list):
                return cached["items"]
        except (OSError, ValueError):
            pass

    out: list[dict] = []
    for sub in sorted(base.iterdir()):
        if not sub.is_dir():
            continue
        skill_file = sub / "SKILL.md"
        if not skill_file.is_file():
            continue
        try:
            text = skill_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        usage = _parse_summary(text)
        out.append({
            "layer": layer,
            "name": sub.name,
            "usage": usage,
            "path": f"{'skills' if layer == 'core' else 'custom-skills'}/{sub.name}/SKILL.md",
            "_fields": {
                "name": sub.name,
                "keywords": "",
                "trigger": _parse_trigger_line(text),
                "category": "",
                "usage_zh": usage,
                "description": "",
                "description_en": "",
                "source": "",
            },
        })

    if layer == "local" and use_cache:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps({"fingerprint": fp, "count": len(out), "items": out}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, cache_path)
        except OSError:
            pass
    return out


def reindex_local_skills(custom_dir: Path | None = None) -> dict:
    _, local_dir, _, _ = _resolve_paths(None, custom_dir, None, None)
    items = _scan_local_dir(local_dir, "local", use_cache=False)
    cache_path = _index_cache_path()
    fp = _dir_fingerprint(local_dir)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"fingerprint": fp, "count": len(items), "items": items}, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(tmp, cache_path)
    return {"indexed_dir": str(local_dir), "count": len(items), "cache_path": str(cache_path)}


_CATALOG_CACHE: dict[str, tuple[float, int, list[dict]]] = {}


def _load_catalog_entries(
    bilingual_path: Path, refined_path: Path
) -> list[dict]:
    direct_idx_path = Path(refined_path).parent / "direct-use-index.json"
    key_parts: list[str] = []
    for p in (bilingual_path, refined_path, direct_idx_path):
        try:
            st = Path(p).stat()
            key_parts.append(f"{p}|{st.st_mtime_ns}|{st.st_size}")
        except OSError:
            key_parts.append(f"{p}|missing")
    key = "\n".join(key_parts)
    cached = _CATALOG_CACHE.get(key)
    if cached is not None:
        return cached[2]

    by_id: dict[str, dict] = {}
    order: list[str] = []
    for path in (bilingual_path, refined_path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        skills = data.get("skills") if isinstance(data, dict) else data
        if not isinstance(skills, list):
            continue
        for entry in skills:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("id") or entry.get("name") or "").strip()
            if not sid:
                continue
            if sid not in by_id:
                by_id[sid] = dict(entry)
                order.append(sid)
            else:
                for k, v in entry.items():
                    if v not in (None, "", [], {}):
                        by_id[sid][k] = v

    if direct_idx_path.is_file():
        try:
            index = json.loads(direct_idx_path.read_text(encoding="utf-8"))
            for item in index.get("items", []) if isinstance(index, dict) else []:
                sid = str(item.get("id") or "").strip()
                if sid in by_id:
                    e = by_id[sid]
                    e.setdefault("keywords", item.get("keywords") or [])
                    e.setdefault("disk_path", item.get("disk_path") or "")
                    if not e.get("description_zh_refined"):
                        e["description_zh_refined"] = item.get("description_zh_refined") or ""
        except (OSError, ValueError):
            pass

    entries = [by_id[sid] for sid in order]
    _CATALOG_CACHE.clear()
    _CATALOG_CACHE[key] = (0.0, 0, entries)
    return entries


def _catalog_candidates(
    bilingual_path: Path, refined_path: Path
) -> list[dict]:
    out: list[dict] = []
    for e in _load_catalog_entries(bilingual_path, refined_path):
        dup_action = str(e.get("duplicate_action") or "").lower()
        if dup_action in ("drop", "hide", "remove"):
            continue
        sid = str(e.get("id") or e.get("name") or "")
        name = str(e.get("name") or sid)
        zh = str(e.get("description_zh_refined") or e.get("description_zh") or "")
        en = str(
            e.get("description_en_refined")
            or e.get("description_en_restored")
            or e.get("description_en")
            or e.get("description")
            or ""
        )
        keywords = e.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [keywords]
        disk_path = str(e.get("disk_path") or "")
        usage = (zh or en)[:120]
        is_duplicate = bool(e.get("duplicate_of"))
        out.append({
            "layer": "catalog",
            "name": name,
            "usage": usage,
            "path": disk_path or f"github-skills/{sid}",
            "category": str(e.get("category_refined") or e.get("category") or ""),
            "func": str(e.get("func") or ""),
            "_is_duplicate": is_duplicate,
            "_fields": {
                "name": f"{name} {sid}",
                "keywords": " ".join(str(k) for k in keywords),
                "trigger": "",
                "category": f"{e.get('category_refined') or ''} {e.get('category') or ''} {e.get('func') or ''}",
                "usage_zh": zh,
                "description": str(e.get("description") or ""),
                "description_en": en[:400],
                "source": str(e.get("source") or ""),
            },
            "_entry": e,
        })
    return out


_NEG_CLAUSE_RE = re.compile(
    r"(?:不要|不用|别用|无需|不需要|排除|不涉及|avoid|without|exclude|no\s+)[\u4e00-\u9fffA-Za-z0-9_\- ]{1,24}",
    re.IGNORECASE,
)


def _split_negation(query: str) -> tuple[str, list[str]]:
    neg_phrases: list[str] = []

    def _collect(m: re.Match) -> str:
        neg_phrases.append(m.group(0))
        return " "

    pos_query = _NEG_CLAUSE_RE.sub(_collect, query or "")
    neg_tokens: list[str] = []
    for phrase in neg_phrases:
        cleaned = re.sub(
            r"^(?:不要|不用|别用|无需|不需要|排除|不涉及|avoid|without|exclude|no\s+)",
            "",
            phrase.strip(),
            flags=re.IGNORECASE,
        ).strip()
        for t in _tokenize_core(cleaned):
            if t not in neg_tokens:
                neg_tokens.append(t)
    return pos_query.strip(), neg_tokens


def _tokenize_core(query: str) -> list[str]:
    q = (query or "").lower().strip()
    if not q:
        return []
    tokens: list[str] = []

    def _add(t: str) -> None:
        t = t.strip()
        if t and t not in _STOPWORDS and t not in tokens:
            tokens.append(t)

    for word in _EN_WORD_RE.findall(q):
        if len(word) >= 3 and word not in _STOPWORDS:
            _add(word)
            for zh in _EN_ZH.get(word, []):
                _add(zh)
    for run in _ZH_RUN_RE.findall(q):
        if run not in _STOPWORDS:
            _add(run)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _STOPWORDS:
                _add(bg)
        for zh_key, ens in _ZH_EN.items():
            if zh_key in run:
                _add(zh_key)
                for en in ens:
                    _add(en)
                for syn in _ZH_SYNONYMS.get(zh_key, []):
                    _add(syn)
    return tokens


def _tokenize_query(query: str) -> list[str]:
    pos_query, _ = _split_negation(query)
    return _tokenize_core(pos_query)


def _misalignment_multiplier(query_tokens: list[str], fields: dict[str, str]) -> float:
    qset = set(query_tokens)
    cand_blob = f"{fields.get('name', '')} {fields.get('category', '')} {fields.get('keywords', '')} {fields.get('usage_zh', '')}".lower()
    mult = 1.0
    for rule in _MISALIGNMENT_RULES:
        if (qset & rule["query_triggers"]) and not (qset & rule["query_allows"]):
            if any(p in cand_blob for p in rule["candidate_penalize"]):
                mult = min(mult, float(rule["penalty_factor"]))
    return mult


def _compute_token_idf(candidates: list[dict], tokens: list[str]) -> dict[str, float]:
    """Compute lightweight local IDF for query tokens over the candidate pool.

    High-frequency generic tokens appearing in >20% of skills are smoothly
    downweighted so rare domain terms dominate ranking.
    """
    n = len(candidates)
    if n < 20 or not tokens:
        return {t: 1.0 for t in tokens}
    df: dict[str, int] = {t: 0 for t in tokens}
    for c in candidates:
        f = c["_fields"]
        blob = f"{f.get('name', '')} {f.get('keywords', '')} {f.get('usage_zh', '')} {f.get('description_en', '')}".lower()
        for t in tokens:
            if t in blob:
                df[t] += 1
    idf: dict[str, float] = {}
    for t, count in df.items():
        if t in _GENERIC_VERBS:
            idf[t] = 0.45
        else:
            # Smooth IDF normalized around 1.0 (range ~0.4 to 1.4)
            ratio = count / n
            if ratio > 0.25:
                idf[t] = 0.4
            elif ratio > 0.10:
                idf[t] = 0.7
            else:
                idf[t] = min(1.35, round(0.75 + 0.15 * math.log((n + 1) / (count + 1)), 2))
    return idf


def _score_detail(
    fields: dict[str, str],
    tokens: list[str],
    *,
    is_duplicate: bool = False,
    neg_tokens: list[str] | None = None,
    idf_map: dict[str, float] | None = None,
) -> tuple[float, list[str], list[str]]:
    score = 0.0
    matched: set[str] = set()
    field_hits: set[str] = set()
    lowered = {k: (v or "").lower() for k, v in fields.items()}
    name_tokens = set(re.split(r"[-_\s]+", lowered.get("name", ""))) - {""}
    for tok in tokens:
        if not tok:
            continue
        base_w = 0.5 if len(tok) == 2 and _ZH_RUN_RE.fullmatch(tok) else 1.0
        idf_w = idf_map.get(tok, 1.0) if idf_map else (0.5 if tok in _GENERIC_VERBS else 1.0)
        tok_weight = base_w * idf_w
        for field, weight in _FIELD_WEIGHTS.items():
            hay = lowered.get(field, "")
            if not hay:
                continue
            if field == "name":
                parts = [p for p in re.split(r"[-_\s]+", tok) if p]
                if any(
                    p == nt or (len(p) >= 4 and nt.startswith(p))
                    for p in parts for nt in name_tokens
                ):
                    score += weight * tok_weight
                    matched.add(tok)
                    field_hits.add("name")
                elif tok in hay:
                    score += weight * tok_weight * 0.3
                    matched.add(tok)
                    field_hits.add("name")
                continue
            if tok in hay:
                score += weight * tok_weight
                matched.add(tok)
                field_hits.add(field)
        if tok in name_tokens:
            score += 5.0 * idf_w
            field_hits.add("name_exact")
    if matched:
        score += 2.0 * len(matched)
    if is_duplicate:
        score *= 0.65
    score *= _misalignment_multiplier(tokens, fields)
    if neg_tokens:
        cand_blob = " ".join(lowered.values())
        if any(nt in cand_blob for nt in neg_tokens if len(nt) >= 2):
            score *= 0.1
    return round(score, 2), sorted(matched), sorted(field_hits)


def _score(fields: dict[str, str], tokens: list[str]) -> float:
    s, _, _ = _score_detail(fields, tokens)
    return s


def _load_candidate_pool(
    layer: str,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> list[dict]:
    core_dir, local_dir, bi_path, ref_path = _resolve_paths(
        skills_dir, custom_dir, bilingual_path, refined_path
    )
    candidates: list[dict] = []
    if layer in ("all", "local"):
        candidates += _scan_local_dir(core_dir, "core")
        candidates += _scan_local_dir(local_dir, "local")
    if layer in ("all", "catalog"):
        candidates += _catalog_candidates(bi_path, ref_path)
    return candidates


def _rank_candidates(
    candidates: list[dict],
    query: str,
    top: int = 10,
) -> list[dict]:
    pos_query, neg_tokens = _split_negation(query)
    tokens = _tokenize_core(pos_query)
    if not tokens:
        return []
    idf_map = _compute_token_idf(candidates, tokens)
    scored: list[tuple[float, int, str, dict]] = []
    for c in candidates:
        s, matched_toks, field_hits = _score_detail(
            c["_fields"],
            tokens,
            is_duplicate=bool(c.get("_is_duplicate")),
            neg_tokens=neg_tokens,
            idf_map=idf_map,
        )
        if s <= 0:
            continue
        summary = {
            "layer": c["layer"],
            "name": c["name"],
            "usage": c["usage"],
            "path": c["path"],
            "score": s,
            "matched_tokens": matched_toks[:8],
            "field_hits": field_hits,
        }
        if c.get("category"):
            summary["category"] = c["category"]
        if c.get("func"):
            summary["func"] = c["func"]
        scored.append((s, _LAYER_PRIORITY[c["layer"]], c["name"], summary))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))

    seen: set[str] = set()
    out: list[dict] = []
    for _s, _prio, name, summary in scored:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(summary)
        if len(out) >= top:
            break
    return out


def find_skills(
    query: str,
    top: int = 10,
    layer: str = "all",
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> list[dict]:
    if layer not in ("all", "local", "catalog"):
        raise SkillError("invalid_layer", f"unknown layer: {layer!r}")
    top = max(1, min(int(top), 50))
    candidates = _load_candidate_pool(layer, skills_dir, custom_dir, bilingual_path, refined_path)
    return _rank_candidates(candidates, query, top=top)


def _auto_angles(task: str) -> list[str]:
    raw_q = (task or "").strip()
    pos_q, _ = _split_negation(raw_q)
    q = pos_q or raw_q
    if not q:
        return []
    angles: list[str] = [q]
    en_terms: list[str] = []
    for w in _EN_WORD_RE.findall(q.lower()):
        if len(w) >= 3 and w not in _STOPWORDS and w not in en_terms:
            en_terms.append(w)
    for run in _ZH_RUN_RE.findall(q):
        for zh_key, ens in _ZH_EN.items():
            if zh_key in run:
                for en in ens[:2]:
                    if en not in en_terms:
                        en_terms.append(en)
    if en_terms:
        en_angle = " ".join(en_terms[:8])
        if en_angle.lower() != q.lower():
            angles.append(en_angle)
    zh_terms: list[str] = []
    for run in _ZH_RUN_RE.findall(q):
        for zh_key in _ZH_EN:
            if zh_key in run and zh_key not in zh_terms:
                zh_terms.append(zh_key)
                for syn in _ZH_SYNONYMS.get(zh_key, [])[:1]:
                    if syn not in zh_terms:
                        zh_terms.append(syn)
    if len(zh_terms) >= 2:
        zh_angle = " ".join(zh_terms[:6])
        if zh_angle not in angles:
            angles.append(zh_angle)
    return angles[:3]


def pick_skills(
    task: str,
    *,
    angles: list[str] | None = None,
    top: int = 5,
    max_pick: int = 3,
    min_score: float = 8.0,
    layer: str = "all",
    exclude: list[str] | None = None,
    use_feedback: bool = True,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> dict:
    """Multi-angle smart skill picker with single-pass candidate pool + RRF + IDF."""
    if layer not in ("all", "local", "catalog"):
        raise SkillError("invalid_layer", f"unknown layer: {layer!r}")
    max_pick = max(1, min(int(max_pick), 5))
    top = max(max_pick, min(int(top), 20))
    exclude_set = {x.strip().lower() for x in (exclude or []) if x.strip()}
    used_angles = [a.strip() for a in (angles or _auto_angles(task)) if a and a.strip()]
    if not used_angles:
        return {
            "task": task,
            "angles_used": [],
            "min_score": min_score,
            "picked": [],
            "candidates": [],
            "recommendation": "任务描述为空，未推荐技能。",
        }

    # v3 speedup: load Layer A/B/C pool ONCE and reuse across all angles!
    pool = _load_candidate_pool(layer, skills_dir, custom_dir, bilingual_path, refined_path)
    usage_map = memory_mod.get_skill_usage_map() if use_feedback else {}
    rrf_k = 20.0
    agg: dict[str, dict] = {}

    for angle_idx, angle in enumerate(used_angles):
        hits = _rank_candidates(pool, angle, top=15)
        for rank, item in enumerate(hits, start=1):
            key = item["name"].lower()
            if key in exclude_set:
                continue
            rrf_gain = 100.0 / (rrf_k + rank)
            if key not in agg:
                agg[key] = {
                    "layer": item["layer"],
                    "name": item["name"],
                    "usage": item["usage"],
                    "path": item["path"],
                    "category": item.get("category", ""),
                    "func": item.get("func", ""),
                    "peak_score": float(item["score"]),
                    "rrf_score": rrf_gain,
                    "matched_angles": [angle_idx + 1],
                    "matched_tokens": set(item.get("matched_tokens") or []),
                    "field_hits": set(item.get("field_hits") or []),
                }
            else:
                cur = agg[key]
                cur["peak_score"] = max(cur["peak_score"], float(item["score"]))
                cur["rrf_score"] += rrf_gain
                if (angle_idx + 1) not in cur["matched_angles"]:
                    cur["matched_angles"].append(angle_idx + 1)
                cur["matched_tokens"].update(item.get("matched_tokens") or [])
                cur["field_hits"].update(item.get("field_hits") or [])
                if _LAYER_PRIORITY[item["layer"]] < _LAYER_PRIORITY[cur["layer"]]:
                    cur["layer"] = item["layer"]
                    cur["path"] = item["path"]

    ranked: list[dict] = []
    for key, cur in agg.items():
        fb = usage_map.get(key)
        fb_adj = 0.0
        if fb:
            fb_adj = min(6.0, fb["useful_count"] * 1.5) - min(15.0, fb["mismatch_count"] * 4.0)
        final_score = round(cur["peak_score"] + cur["rrf_score"] * 1.5 + fb_adj, 2)
        if final_score >= max(min_score * 1.6, 16.0) and (
            "name" in cur["field_hits"] or "name_exact" in cur["field_hits"] or "keywords" in cur["field_hits"] or "trigger" in cur["field_hits"]
        ):
            tier = "high"
        elif final_score >= min_score:
            tier = "medium"
        else:
            tier = "low"
        reason_parts = []
        if cur["matched_tokens"]:
            reason_parts.append(f"命中词: {', '.join(sorted(cur['matched_tokens'])[:5])}")
        if cur["field_hits"]:
            reason_parts.append(f"命中字段: {', '.join(sorted(cur['field_hits'])[:4])}")
        if len(cur["matched_angles"]) > 1:
            reason_parts.append(f"多角度一致({len(cur['matched_angles'])}/{len(used_angles)})")
        if fb_adj > 0:
            reason_parts.append(f"历史好评加权(+{fb_adj:.1f})")
        elif fb_adj < 0:
            reason_parts.append(f"历史误匹配降权({fb_adj:.1f})")

        ranked.append({
            "layer": cur["layer"],
            "name": cur["name"],
            "usage": cur["usage"],
            "path": cur["path"],
            "category": cur["category"],
            "func": cur["func"],
            "peak_score": round(cur["peak_score"], 2),
            "final_score": final_score,
            "confidence_tier": tier,
            "matched_angles": cur["matched_angles"],
            "matched_tokens": sorted(cur["matched_tokens"])[:8],
            "field_hits": sorted(cur["field_hits"]),
            "reason": "；".join(reason_parts),
            "load_cmd": f"skill load {cur['name']}",
        })

    ranked.sort(key=lambda r: (-r["final_score"], _LAYER_PRIORITY[r["layer"]], r["name"]))
    candidates = ranked[:top]
    # Local merge fix (2026-12-02 live-catalog check): a single rare
    # Chinese bigram in usage_zh (peak 5.38) plus RRF bonus passed the
    # old 0.6*min_score peak gate, so a dinner question picked two
    # unrelated skills on the real catalog while the fixture eval
    # stayed green. Require the raw peak itself to clear min_score.
    picked = [
        c for c in candidates
        if c["final_score"] >= min_score and c["peak_score"] >= min_score
    ][:max_pick]

    if picked:
        names = "、".join(p["name"] for p in picked)
        rec = f"建议加载 {len(picked)} 个高匹配技能：{names}。"
    else:
        rec = "未找到达到质量阈值的本地对口技能（可用 `skill discover` 或 `autopilot start --auto-github` 从 GitHub 自动寻找高星技能）。"

    return {
        "task": task,
        "angles_used": used_angles,
        "min_score": min_score,
        "picked": picked,
        "candidates": candidates,
        "recommendation": rec,
    }




# ---------------------------------------------------------------- v10.3 Autonomous Skill Discovery
_BILINGUAL_SYNONYMS: tuple[tuple[str, str], ...] = (
    ("液态玻璃", "liquid glass glassmorphism"),
    ("毛玻璃", "glassmorphism frosted glass blur"),
    ("金属反射", "metallic reflection pbr shader"),
    ("材质", "material pbr"),
    ("分镜", "storyboard scene shot"),
    ("口播", "voiceover narration script"),
    ("剪辑", "video editing ffmpeg montage"),
    ("字幕", "subtitle caption srt"),
    ("动效", "animation motion spring micro-interaction"),
    ("落地页", "landing page hero showcase"),
    ("仪表盘", "dashboard analytics ui"),
    ("防爆仓", "context compaction guard"),
    ("评审", "code review adversarial critique"),
    ("重构", "refactor architecture cleanup"),
    ("研报", "research report analysis synthesis"),
    ("数据分析", "data analytics pandas sql visualization"),
    ("转场", "video transition animation"),
    ("场景切换", "scene transition camera"),
    ("小组件", "ui widget component"),
    ("组件", "ui component design system"),
    ("动画", "animation motion"),
    ("配音", "voiceover text to speech"),
    ("钩子", "video hook retention"),
    ("留存", "retention pacing"),
    ("视频", "video editing remotion"),
)

_DOMAIN_CATEGORY_AFFINITY: dict[str, tuple[str, ...]] = {
    "web_3d": ("3d", "动效", "前端", "设计", "webgl", "three"),
    "web_frontend": ("前端", "设计", "开发", "web", "ui", "react"),
    "backend_cli": ("开发", "编程", "ai智能体", "测试", "cli", "python"),
    "video_media": ("视频", "卖货", "脚本", "音频", "剪辑", "video"),
    "content_research": ("自媒体", "营销", "文案", "办公", "分析", "内容"),
    "data_analytics": ("数据", "分析", "办公", "开发"),
    "design_ui": ("设计", "前端", "3d", "动效", "ui", "图像"),
}


def _expand_bilingual_query(query: str) -> str:
    extra: list[str] = []
    low = query.lower()
    for zh, en in _BILINGUAL_SYNONYMS:
        if zh in low:
            extra.append(en)
    return f"{query} {' '.join(extra)}".strip() if extra else query


def _domain_multiplier(domain: str | None, category: str, func: str, name: str) -> float:
    if not domain or domain not in _DOMAIN_CATEGORY_AFFINITY:
        return 1.0
    hay = f"{category} {func} {name}".lower()
    if any(k in hay for k in _DOMAIN_CATEGORY_AFFINITY[domain]):
        return 1.25
    # Mildly demote clearly unrelated domain categories
    for other_dom, kws in _DOMAIN_CATEGORY_AFFINITY.items():
        if other_dom != domain and any(k in hay for k in kws):
            return 0.78
    return 1.0


def recall_skills(
    queries: list[str],
    *,
    top: int = 25,
    layer: str = "all",
    domain: str | None = None,
    hybrid: bool = True,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> dict:
    """Stage-1 wide recall for LLM semantic reranking (v4).

    Instead of relying on keyword Top-3, returns up to `top` (default 25)
    diverse candidates with rich Chinese/English summaries, categories,
    and keywords so Muse's LLM brain can semantically evaluate and rerank
    them against the user's deepened intent.
    """
    if layer not in ("all", "local", "catalog"):
        raise SkillError("invalid_layer", f"unknown layer: {layer!r}")
    top = max(5, min(int(top), 50))
    clean_queries = [q.strip() for q in queries if q and q.strip()]
    if not clean_queries:
        return {"queries": [], "count": 0, "candidates": []}

    pool = _load_candidate_pool(layer, skills_dir, custom_dir, bilingual_path, refined_path)
    by_name_meta = {c["name"].lower(): c for c in pool}
    agg: dict[str, dict] = {}
    rrf_k = 30.0

    usage_map: dict[str, dict] = {}
    try:
        from . import memory as _mem_mod
        usage_map = _mem_mod.get_skill_usage_map()
    except Exception:
        usage_map = {}
    for q_idx, q in enumerate(clean_queries):
        expanded_q = _expand_bilingual_query(q)
        hits = _rank_candidates(pool, expanded_q, top=top)
        for rank, item in enumerate(hits, start=1):
            key = item["name"].lower()
            gain = 100.0 / (rrf_k + rank)
            raw_c = by_name_meta.get(key) or {}
            fields = raw_c.get("_fields") or {}
            if key not in agg:
                agg[key] = {
                    "layer": item["layer"],
                    "name": item["name"],
                    "category": item.get("category") or "",
                    "func": item.get("func") or "",
                    "usage_zh": (fields.get("usage_zh") or item.get("usage") or "")[:180],
                    "usage_en": (fields.get("description_en") or fields.get("description") or "")[:200],
                    "keywords": (fields.get("keywords") or "")[:120],
                    "path": item["path"],
                    "recall_score": round(float(item["score"]) + gain, 2),
                    "matched_queries": [q_idx + 1],
                }
            else:
                cur = agg[key]
                cur["recall_score"] = round(cur["recall_score"] + gain + float(item["score"]) * 0.25, 2)
                if (q_idx + 1) not in cur["matched_queries"]:
                    cur["matched_queries"].append(q_idx + 1)
                if _LAYER_PRIORITY[item["layer"]] < _LAYER_PRIORITY[cur["layer"]]:
                    cur["layer"] = item["layer"]
                    cur["path"] = item["path"]

    # v10.4 Hybrid RRF: fuse local multilingual vector search alongside BM25/keyword recall
    vec_backend = None
    if hybrid and pool:
        try:
            from . import vector_index as _vec_mod
            for q_idx, q in enumerate(clean_queries):
                cand_hint = set(agg.keys()) if (_vec_mod._np is None and len(agg) >= 15) else None
                vres = _vec_mod.vector_search_skills(_expand_bilingual_query(q), pool=pool, top=top, candidate_names=cand_hint)
                vec_backend = vres.get("backend")
                for vrank, vh in enumerate(vres.get("hits", []), start=1):
                    vkey = vh["name"].lower()
                    vgain = (90.0 / (rrf_k + vrank)) * max(0.35, float(vh["similarity"]))
                    raw_c = by_name_meta.get(vkey)
                    if not raw_c:
                        continue
                    fields = raw_c.get("_fields") or {}
                    if vkey not in agg:
                        agg[vkey] = {
                            "layer": raw_c["layer"],
                            "name": raw_c["name"],
                            "category": raw_c.get("category") or "",
                            "func": raw_c.get("func") or "",
                            "usage_zh": (fields.get("usage_zh") or raw_c.get("usage") or "")[:180],
                            "usage_en": (fields.get("description_en") or fields.get("description") or "")[:200],
                            "keywords": (fields.get("keywords") or "")[:120],
                            "path": raw_c["path"],
                            "recall_score": round(vgain, 2),
                            "vector_sim": vh["similarity"],
                            "matched_queries": [q_idx + 1],
                        }
                    else:
                        agg[vkey]["recall_score"] = round(agg[vkey]["recall_score"] + vgain, 2)
                        agg[vkey]["vector_sim"] = max(float(agg[vkey].get("vector_sim") or 0.0), vh["similarity"])
        except Exception:
            pass

    for item in agg.values():
        mult = _domain_multiplier(domain, item.get("category", ""), item.get("func", ""), item.get("name", ""))
        u = usage_map.get(item["name"]) or {}
        fb_delta = min(8.0, float(u.get("useful_count", 0)) * 2.0) - min(15.0, float(u.get("mismatch_count", 0)) * 5.0)
        item["recall_score"] = round(max(0.1, item["recall_score"] * mult + fb_delta), 2)
    ranked = sorted(
        agg.values(),
        key=lambda x: (-x["recall_score"], _LAYER_PRIORITY.get(x["layer"], 9), x["name"]),
    )[:top]
    return {
        "queries": clean_queries,
        "count": len(ranked),
        "candidates": ranked,
        "rerank_instruction": (
            "请由 Muse 大脑通读以上候选摘要，对照 EXECUTION_PROMPT.md 中最难的质量瓶颈做语义精排，"
            "挑出真正能拉高成品上限的 1-3 个技能并执行 `skill load`；不要只看关键词字面匹配。"
        ),
    }


def _catalog_entry_for(
    name: str, bilingual_path: Path, refined_path: Path
) -> dict | None:
    wanted = name.lower()
    for e in _load_catalog_entries(bilingual_path, refined_path):
        if str(e.get("id") or "").lower() == wanted or str(e.get("name") or "").lower() == wanted:
            return e
    return None


def _synthesise_catalog_content(entry: dict) -> str:
    sid = str(entry.get("id") or entry.get("name") or "")
    zh = str(entry.get("description_zh_refined") or entry.get("description_zh") or "")
    en = str(
        entry.get("description_en_refined")
        or entry.get("description_en_restored")
        or entry.get("description_en")
        or entry.get("description")
        or ""
    )
    lines = [
        f"# {sid}",
        "",
        f"来源：github-skills 全量库（{entry.get('source') or ''}），分类："
        f"{entry.get('category_refined') or entry.get('category') or ''}"
        f" / {entry.get('func') or ''}",
        f"本地磁盘：{entry.get('disk_path') or '（全量库中无对应 SKILL.md 落盘）'}",
        "",
    ]
    if zh:
        lines += ["## 中文简介", "", zh, ""]
    if en:
        lines += ["## English description", "", en, ""]
    prompt = str(entry.get("prompt") or "")
    if prompt:
        lines += ["## 调用提示", "", prompt, ""]
    return "\n".join(lines).strip() + "\n"


def _record_usage_safe(name: str, event: str) -> None:
    try:
        memory_mod.record_skill_event(name, event)  # type: ignore[arg-type]
    except Exception:
        pass


def _loaded_skill_result(name: str, trigger: str, text: str, layer: str, path: str,
                         *, summary_only: bool = False, run_id: str | None = None) -> dict:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    _record_usage_safe(name, "load")
    try:
        from . import usage_log as _usage
        _usage.log_feature(
            "skill_load", run_id=run_id, skill=name, layer=layer, path=path,
            content_hash=digest, chars=len(text), summary_only=summary_only,
        )
    except Exception:
        pass
    return {
        "name": name,
        "trigger": trigger,
        "content": text,
        "layer": layer,
        "path": path,
        "content_hash": digest,
        "chars": len(text),
        "summary_only": summary_only,
    }


def load_skill(
    name: str,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
    *,
    run_id: str | None = None,
) -> dict:
    core_dir, local_dir, bi_path, ref_path = _resolve_paths(
        skills_dir, custom_dir, bilingual_path, refined_path
    )
    try:
        _, text = _read_skill_file(name, core_dir)
        return _loaded_skill_result(
            name, _parse_trigger(text), text, "core", f"skills/{name}/SKILL.md", run_id=run_id
        )
    except SkillError as exc:
        if exc.code == "invalid_skill_name":
            if ".." in name or name.startswith(("/", "\\")) or "\\" in name:
                raise
        elif exc.code != "skill_not_found":
            raise
    if _NAME_RE.match(name) or _PROMOTE_NAME_RE.match(name):
        try:
            _, text = _read_skill_file(name, local_dir)
            summary_only = False
            source_marker = Path(local_dir) / name / "_source.json"
            if source_marker.is_file():
                try:
                    summary_only = bool(json.loads(source_marker.read_text(encoding="utf-8")).get("summary_only"))
                except Exception:
                    summary_only = True
            return _loaded_skill_result(
                name, _parse_summary(text), text, "local",
                f"custom-skills/{name}/SKILL.md", summary_only=summary_only, run_id=run_id,
            )
        except SkillError as exc:
            if exc.code not in ("skill_not_found", "invalid_skill_name"):
                raise
    if ".." in name or name.startswith(("/", "\\")):
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    entry = _catalog_entry_for(name, bi_path, ref_path)
    if entry is None:
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    disk_path = str(entry.get("disk_path") or "")
    if disk_path:
        candidate = (WORKSPACE_ROOT / disk_path).resolve()
        base = CUSTOM_SKILLS_DIR.resolve()
        if str(candidate).startswith(str(base)) and candidate.is_file():
            text = candidate.read_text(encoding="utf-8", errors="ignore")
            summary_only = False
            marker = candidate.parent / "_source.json"
            if marker.is_file():
                try:
                    summary_only = bool(json.loads(marker.read_text(encoding="utf-8")).get("summary_only"))
                except Exception:
                    summary_only = True
            return _loaded_skill_result(
                str(entry.get("name") or name), _parse_summary(text), text,
                "catalog", disk_path, summary_only=summary_only, run_id=run_id,
            )
    content = _synthesise_catalog_content(entry)
    zh = str(entry.get("description_zh_refined") or entry.get("description_zh") or "")
    return _loaded_skill_result(
        str(entry.get("name") or name),
        (zh or content.splitlines()[0])[:120],
        content,
        "catalog",
        f"github-skills/{entry.get('id') or name}",
        summary_only=True,
        run_id=run_id,
    )

def promote_skill(
    name: str,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> dict:
    if not _PROMOTE_NAME_RE.match(name):
        raise SkillError("invalid_skill_name", f"invalid skill name: {name!r}")
    _, local_dir, bi_path, ref_path = _resolve_paths(
        None, custom_dir, bilingual_path, refined_path
    )
    target = Path(local_dir) / name / "SKILL.md"
    if target.is_file():
        return {"name": name, "path": f"custom-skills/{name}/SKILL.md",
                "layer": "local", "created": False, "source_layer": "local"}
    entry = _catalog_entry_for(name, bi_path, ref_path)
    if entry is None:
        raise SkillError("skill_not_found", f"no catalog skill named {name!r}")
    disk_path = str(entry.get("disk_path") or "")
    content: str | None = None
    source_layer = "catalog"
    if disk_path:
        candidate = (WORKSPACE_ROOT / disk_path).resolve()
        base = CUSTOM_SKILLS_DIR.resolve()
        if str(candidate).startswith(str(base)) and candidate.is_file():
            content = candidate.read_text(encoding="utf-8", errors="ignore")
    if content is None:
        content = _synthesise_catalog_content(entry)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    if content == _synthesise_catalog_content(entry):
        (target.parent / "_source.json").write_text(json.dumps({
            "source_layer": "catalog_summary",
            "summary_only": True,
            "promoted_from": name,
        }, ensure_ascii=False), encoding="utf-8")
    _record_usage_safe(name, "promote")
    return {"name": name, "path": f"custom-skills/{name}/SKILL.md",
            "layer": "local", "created": True, "source_layer": source_layer}


_REF_DIRS = ("references", "scripts")


def load_ref(
    name: str,
    ref: str,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
) -> dict:
    if not (_NAME_RE.match(name) or _PROMOTE_NAME_RE.match(name)):
        raise SkillError("invalid_skill_name", f"invalid skill name: {name!r}")
    if not ref or ref.startswith("/") or "\\" in ref:
        raise SkillError("invalid_ref", f"invalid ref path: {ref!r}")
    parts = ref.split("/")
    if len(parts) < 2 or parts[0] not in _REF_DIRS or any(p in ("", ".", "..") for p in parts):
        raise SkillError(
            "invalid_ref", f"ref must live under references/ or scripts/: {ref!r}"
        )
    core_dir, local_dir, _, _ = _resolve_paths(skills_dir, custom_dir, None, None)
    for layer_name, root in (("core", core_dir), ("local", local_dir)):
        base = (Path(root) / name).resolve()
        path = (base / ref).resolve()
        if str(path).startswith(str(base)) and path.is_file():
            return {
                "name": name,
                "layer": layer_name,
                "ref": ref,
                "content": path.read_text(encoding="utf-8", errors="ignore"),
            }
    raise SkillError("ref_not_found", f"no such ref in skill {name!r}: {ref!r}")


def match_skills(query: str | None, skills_dir: Path = SKILLS_DIR) -> list[dict]:
    skills = list_skills(skills_dir)
    if not query:
        return skills
    tokens = [t for t in query.lower().split() if t]
    if not tokens:
        return skills
    return [
        s
        for s in skills
        if any(t in f"{s['name']} {s['trigger']}".lower() for t in tokens)
    ]


def _github_queries(raw: str, github_q: str) -> list[tuple[str, int]]:
    """Build precise English GitHub queries (v10.6): skill repos, mature
    projects, domain core terms. Never raw Chinese, never over-broad."""
    # First English word of each matched synonym group, in task order,
    # so later concepts (转场) are not crowded out by earlier phrases.
    en_terms = [t for t in _EN_WORD_RE.findall(raw.lower()) if t not in _STOPWORDS]
    for zh, en in _BILINGUAL_SYNONYMS:
        if zh in raw:
            en_terms.extend(en.split()[:2])
    uniq = list(dict.fromkeys(en_terms))
    core = " ".join(uniq[:4]).strip()
    domain_core = " ".join((github_q or "").split()[:3]).strip()
    queries: list[tuple[str, int]] = []
    if core:
        queries.append((f"{core} skill", 5))
        queries.append((" ".join(uniq[:2]), 50))
    if domain_core and domain_core.lower() not in core.lower():
        queries.append((domain_core, 50))
    return queries[:3] or [(github_q or raw, 50)]


def _quality_score(repo: dict, terms: list[str]) -> tuple[float, list[str]]:
    """Hard quality gates + relevance (v10.6). Stars alone never qualify."""
    import datetime as _dt
    stars = int(repo.get("stars", 0)); forks = int(repo.get("forks", 0))
    score = math.log10(stars + 1) * 10 + math.log10(forks + 1) * 4
    reasons = [f"★{stars}", f"fork {forks}"]
    if repo.get("license"):
        score += 3; reasons.append(f"license {repo['license']}")
    pushed = str(repo.get("pushed_at") or repo.get("updated_at") or "")[:10]
    try:
        age = (_dt.date.today() - _dt.date.fromisoformat(pushed)).days
        if age <= 365:
            score += 5; reasons.append("近一年有更新")
        elif age > 1095:
            score -= 8; reasons.append("三年未更新降权")
    except Exception:
        pass
    hay = f"{repo.get('full_name','')} {repo.get('description','')} {' '.join(repo.get('topics') or [])}".lower()
    hits = [t for t in terms if t in hay]
    score += len(hits) * 4
    if hits:
        reasons.append("命中:" + ",".join(hits[:4]))
    if repo.get("description"):
        score += 2
    return round(score, 2), reasons


def _discover_external_github_skills(raw: str, github_q: str, *, limit: int = 3, timeout: int = 10, run_id: str | None = None) -> tuple[list[dict], str | None]:
    """Branch 2 (v10.6): precise queries, fetch wide, rank by quality +
    relevance, log the search. Search/compare only, never auto-install."""
    from . import usage_log as _usage
    pool: dict[str, dict] = {}
    queries = _github_queries(raw, github_q)
    terms = [t for t in _EN_WORD_RE.findall(_expand_bilingual_query(raw).lower()) if t not in _STOPWORDS]
    try:
        from . import github_skills as _gh_mod
        for q, min_s in queries:
            found = _gh_mod.scout_github_solutions(
                q, limit=max(limit * 3, 5), min_stars=min_s,
                with_readme=False, with_tree=False, timeout=timeout)
            for repo in found.get("solutions", []):
                fn = repo.get("full_name")
                if fn and fn not in pool:
                    pool[fn] = repo
        ranked = []
        for fn, repo in pool.items():
            qscore, reasons = _quality_score(repo, terms)
            ranked.append({
                "source": "github_external",
                "full_name": fn,
                "stars": int(repo.get("stars", 0)),
                "forks": int(repo.get("forks", 0)),
                "license": repo.get("license") or "",
                "pushed_at": repo.get("pushed_at") or "",
                "quality_score": qscore,
                "quality_reasons": reasons,
                "description": (repo.get("description") or "")[:180],
                "url": repo.get("html_url") or f"https://github.com/{fn}",
                "inspect_cmd": f"python3 -m app.cli github inspect {fn}",
            })
        ranked.sort(key=lambda c: c["quality_score"], reverse=True)
        candidates = ranked[:limit]
        _usage.log_feature("github_external_search", run_id=run_id, query=raw[:80],
                           queries=[q for q, _ in queries],
                           pool=len(pool), candidates=len(candidates))
        return candidates, None
    except Exception as exc:
        _usage.log_feature("github_external_search", run_id=run_id, query=raw[:80],
                           queries=[q for q, _ in queries], error=str(exc)[:200])
        return [], str(exc)


def search_github_dimension(
    dimension: str,
    query: str,
    *,
    run_id: str | None = None,
    limit: int = 3,
    min_stars: int = 50,
    timeout: int = 10,
) -> dict:
    """Search exactly one contract dimension and tag every candidate with it."""
    from . import github_skills as _gh_mod
    from . import usage_log as _usage

    terms = [t for t in _EN_WORD_RE.findall(query.lower()) if t not in _STOPWORDS]
    try:
        found = _gh_mod.scout_github_solutions(
            query,
            limit=max(limit, 3),
            min_stars=min_stars,
            with_readme=False,
            with_tree=False,
            timeout=timeout,
        )
        candidates = []
        for repo in found.get("solutions", []):
            qscore, reasons = _quality_score(repo, terms)
            candidates.append({
                "source": "github_ecosystem_dimension",
                "dimension": dimension,
                "full_name": repo.get("full_name"),
                "stars": int(repo.get("stars", 0)),
                "forks": int(repo.get("forks", 0)),
                "license": repo.get("license") or "",
                "pushed_at": repo.get("pushed_at") or "",
                "quality_score": qscore,
                "quality_reasons": reasons,
                "description": (repo.get("description") or "")[:180],
                "url": repo.get("html_url") or f"https://github.com/{repo.get('full_name')}",
                "inspect_cmd": f"python3 -m app.cli github inspect {repo.get('full_name')}",
            })
        candidates.sort(key=lambda c: c["quality_score"], reverse=True)
        candidates = candidates[:limit]
        _usage.log_feature(
            "github_dimension_search", run_id=run_id, dimension=dimension,
            query=query, candidates=len(candidates),
        )
        return {
            "dimension": dimension,
            "github_query": query,
            "status": "discovered",
            "source": "ecosystem",
            "candidates": candidates,
            "error": None,
        }
    except Exception as exc:
        _usage.log_feature(
            "github_dimension_search", run_id=run_id, dimension=dimension,
            query=query, candidates=0, error=str(exc)[:200],
        )
        return {
            "dimension": dimension,
            "github_query": query,
            "status": "pending",
            "source": "ecosystem",
            "candidates": [],
            "error": str(exc)[:300],
        }

def auto_discover_skills(
    task_or_node: str,
    *,
    domain: str | None = None,
    top_k: int = 3,
    min_score: float = 12.0,
    layer: str = "all",
    parallel: bool = True,
    allow_external: bool = True,
    auto_install: bool = False,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
    run_id: str | None = None,
) -> dict:
    """Parallel Local + GitHub Competitive Skill Discovery (v10.5).

    Runs Branch 1 (Local Hybrid BM25 + Vector RRF) and Branch 2 (GitHub Live High-Star Radar)
    CONCURRENTLY via ThreadPoolExecutor so mediocre local skills never trap the agent or block
    better external GitHub solutions. Returns both side-by-side in `unified_shortlist`.
    """
    from concurrent.futures import ThreadPoolExecutor

    raw = (task_or_node or "").strip()
    if not raw:
        return {
            "query": "",
            "domain": domain or "general_mixed",
            "mode": "parallel" if (parallel and allow_external) else "local_only",
            "local_confidence": "low",
            "selected": [],
            "external_candidates": [],
            "unified_shortlist": [],
            "fallback_to_github": True,
        }

    eff_domain = domain
    domain_sq = ""
    github_q = raw[:60]
    try:
        from . import domain_router as _dom_mod
        prof = _dom_mod.classify_domain(raw)
        if not eff_domain and prof.get("primary_domain") != "general_mixed":
            eff_domain = prof["primary_domain"]
        domain_sq = (prof.get("recommended_skill_query") or "").strip()
        if prof.get("recommended_github_query"):
            github_q = prof["recommended_github_query"]
    except Exception:
        pass

    def _run_local() -> list[dict]:
        rec1 = recall_skills(
            [raw],
            top=max(10, top_k * 5),
            layer=layer,
            domain=eff_domain,
            hybrid=True,
            skills_dir=skills_dir,
            custom_dir=custom_dir,
            bilingual_path=bilingual_path,
            refined_path=refined_path,
        )
        picks: list[dict] = []
        seen_nm: set[str] = set()

        def _collect(cands: list[dict], thresh: float) -> None:
            for c in cands:
                nm = c["name"].lower()
                if nm in seen_nm:
                    continue
                if float(c.get("recall_score", 0.0)) >= thresh:
                    seen_nm.add(nm)
                    picks.append({
                        "source": f"local_{c['layer']}",
                        "name": c["name"],
                        "layer": c["layer"],
                        "score": c["recall_score"],
                        "vector_sim": c.get("vector_sim"),
                        "path": c["path"],
                        "usage": c.get("usage_zh") or c.get("usage_en") or "",
                        "load_cmd": f"python3 -m app.cli skill load {c['name']}",
                    })
                if len(picks) >= top_k:
                    break

        _collect(rec1.get("candidates", []), min_score)
        if len(picks) < top_k and domain_sq and domain_sq.lower() != raw.lower():
            rec2 = recall_skills(
                [domain_sq],
                top=max(10, top_k * 4),
                layer=layer,
                domain=eff_domain,
                hybrid=True,
                skills_dir=skills_dir,
                custom_dir=custom_dir,
                bilingual_path=bilingual_path,
                refined_path=refined_path,
            )
            _collect(rec2.get("candidates", []), min_score * 1.15)
        return picks

    # Execute Local + External GitHub Radar IN PARALLEL when allow_external=True
    selected: list[dict] = []
    external_candidates: list[dict] = []
    external_error: str | None = None

    if allow_external and parallel:
        with ThreadPoolExecutor(max_workers=2) as pool_exec:
            f_local = pool_exec.submit(_run_local)
            f_ext = pool_exec.submit(_discover_external_github_skills, raw, github_q, limit=top_k, run_id=run_id)
            selected = f_local.result()
            external_candidates, external_error = f_ext.result()
    else:
        selected = _run_local()
        if allow_external:
            external_candidates, external_error = _discover_external_github_skills(raw, github_q, limit=top_k, run_id=run_id)

    # Optional real security-vetted auto-install of external SKILL.md
    installed_external: list[dict] = []
    if auto_install and external_candidates:
        try:
            from . import github_skills as _gh_mod
            for ext in external_candidates[:2]:
                fn = ext.get("full_name")
                if not fn:
                    continue
                try:
                    inst = _gh_mod.install_github_skill(fn, custom_dir=custom_dir)
                    installed_external.append({
                        "repo": fn,
                        "installed_path": inst.get("installed_path") or inst.get("path"),
                        "vet_passed": True,
                    })
                except Exception:
                    continue
        except Exception:
            pass

    loaded_skills: list[dict] = []
    for item in selected:
        try:
            loaded = load_skill(
                item["name"], skills_dir=skills_dir, custom_dir=custom_dir,
                bilingual_path=bilingual_path, refined_path=refined_path, run_id=run_id,
            )
            loaded_skills.append({
                **loaded,
                "score": item["score"],
                "execution_status": "loaded_not_applied" if not loaded.get("summary_only") else "summary_only_not_executable",
            })
            item["execution_status"] = loaded_skills[-1]["execution_status"]
            item["content_hash"] = loaded.get("content_hash")
        except Exception as exc:
            item["execution_status"] = "load_failed"
            item["load_error"] = str(exc)[:200]

    top_sc = float(selected[0]["score"]) if selected else 0.0
    local_confidence = "high" if top_sc >= max(min_score * 1.6, 22.0) else ("medium" if selected else "low")
    need_github_fallback = bool(local_confidence == "low" or not selected)

    # Unified side-by-side shortlist so the LLM compares Local vs GitHub objectively
    unified_shortlist: list[dict] = []
    for item in selected:
        unified_shortlist.append({
            "origin": "local",
            "name": item["name"],
            "metric": f"score={item['score']} (layer={item['layer']})",
            "summary": item["usage"][:160],
            "action": "apply loaded skill and record evidence" if item.get("execution_status") == "loaded_not_applied" else item["load_cmd"],
        })
    for ext in external_candidates:
        unified_shortlist.append({
            "origin": "github",
            "name": ext["full_name"],
            "metric": f"stars={ext['stars']}",
            "summary": ext["description"][:160],
            "action": ext["inspect_cmd"],
        })

    return {
        "query": raw,
        "domain": eff_domain or "general_mixed",
        "mode": "parallel_local_and_github" if (allow_external and parallel) else "local_only",
        "local_confidence": local_confidence,
        "selected": selected,
        "loaded_skills": loaded_skills,
        "external_candidates": external_candidates,
        "external_error": external_error,
        "installed_external": installed_external,
        "unified_shortlist": unified_shortlist,
        "fallback_to_github": need_github_fallback,
        "github_fallback_cmd": f'python3 -m app.cli github benchmark "{github_q[:50]}" --top 3',
        "selection_instruction": (
            "请客观对比 unified_shortlist 中的本地技能与 GitHub 高星方案，不要偏袒本地库；"
            "若 GitHub 方案更优直接借鉴/安装，并用 `skill feedback <本地劣质技能> --mismatch` 降权劣质本地技能。"
        ),
    }
