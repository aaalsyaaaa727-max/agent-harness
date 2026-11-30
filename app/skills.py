"""Progressive skill loading (strategy §8) — three-layer unified search.

Three stages, only what the task needs:
  1. Discovery: `list_skills` returns name + one-line trigger only —
     no SKILL.md body ever leaves this module at this stage.
     `find_skills` is the same idea across all three layers: it
     returns at most `top` summaries (layer, name, one-line usage,
     path, score) — never the whole catalog, never a body.
  2. Activation: `load_skill` reads the matching SKILL.md in full,
     searching Layer A -> B -> C in that order.
  3. Execution: supporting scripts/references (if any) are loaded
     only when the skill's instructions call for them; this project
     ships text-only skills, so there is nothing to execute yet.

Layers (verified against the real files — no guessing):
  Layer A — core:        ~/workspace/agent-harness/skills/
                         <name>/SKILL.md, `Trigger:` line is the trigger.
  Layer B — local:       ~/workspace/custom-skills/
                         <name>/SKILL.md (entries carry a YAML
                         frontmatter `description:` — that is the
                         summary when there is no `Trigger:` line).
  Layer C — catalog:     ~/workspace/github-skills/
                         * `muse-usable-skills-20261126-v2-bilingual.json`
                           — a dict; `skills` is a list of dicts,
                           each with keys: id, name, description,
                           description_en, description_zh, category,
                           func, source, prompt, status. `description`
                           is the English text truncated at ~200 chars.
                         * `refined-20261130/refined-skills.json`
                           — same ids, overlaid fields:
                           description_en_refined /
                           description_en_restored (full English,
                           recovered from SKILL.md where available),
                           description_zh_refined, keywords (list),
                           category_refined, subcategory, disk_path
                           (`workspace/custom-skills/<id>/SKILL.md`),
                           directly_usable, duplicate_of / duplicate_group
                           / duplicate_action, truncated, refined_note.
                         * `refined-20261130/direct-use-index.json`
                           — directly usable items with keywords
                           + description_zh_refined + disk_path; used
                           only as a fallback when refined-skills.json
                           is missing a keywords/disk_path entry.
    A catalog entry has no full SKILL.md of its own in the JSON: for
    `load`, first try its `disk_path` file (it exists for the
    direct-use items); otherwise synthesise a SKILL.md-shaped text
    from description_zh_refined + description_en_refined/restored.

Chinese queries: tokenisation keeps whole Chinese runs plus their
2-char grams, and a small synonym map translates Chinese task words
to English (长文->long-form, 前端->frontend, 动效->animation …)
and English words back to Chinese, so a Chinese query can hit an
English-only skill and vice versa. Name/keywords/trigger weight
more than description (see _FIELD_WEIGHTS).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = PROJECT_ROOT.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
CUSTOM_SKILLS_DIR = WORKSPACE_ROOT / "custom-skills"
GITHUB_SKILLS_DIR = WORKSPACE_ROOT / "github-skills"
BILINGUAL_JSON = GITHUB_SKILLS_DIR / "muse-usable-skills-20261126-v2-bilingual.json"
REFINED_JSON = GITHUB_SKILLS_DIR / "refined-20261130" / "refined-skills.json"
DIRECT_INDEX_JSON = GITHUB_SKILLS_DIR / "refined-20261130" / "direct-use-index.json"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PROMOTE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TRIGGER_RE = re.compile(r"^trigger:\s*(.+)$", re.IGNORECASE)
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_DESC_RE = re.compile(r"^description:\s*[\"']?(.*?)[\"']?\s*$", re.MULTILINE)
_EN_WORD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# Chinese task word -> English equivalents (and back, reversed below).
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
    "测试": ["testing", "test"],
    "部署": ["deploy", "deployment"],
    "数据": ["data", "analytics"],
    "营销": ["marketing"],
    "文案": ["copywriting", "copy"],
    "剪辑": ["editing", "video editing"],
    "编程": ["programming", "coding", "code"],
    "开发": ["development", "developer", "dev"],
    "后端": ["backend", "back-end"],
    "数据库": ["database"],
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
    "工作流": ["workflow"],
    "智能体": ["agent", "agents"],
    "提示词": ["prompt"],
    "图片": ["image"],
    "音频": ["audio", "music"],
    "播客": ["podcast"],
    "电商": ["ecommerce", "e-commerce"],
    "游戏": ["game"],
    "移动": ["mobile"],
    "网页": ["web", "website"],
    "文章": ["article", "writing"],
    "脚本": ["script", "scripting"],
    "图表": ["diagram", "chart"],
    "翻译": ["translation", "translate"],
}
# Chinese near-synonyms, so a candidate written as 撰写/长篇 still
# matches a query that says 写作/长文 (and vice versa at search time).
_ZH_SYNONYMS: dict[str, list[str]] = {
    "写作": ["撰写"],
    "长文": ["长篇"],
    "润色": ["打磨", "编辑", "修订"],
    "内容": ["文案", "文章"],
    "动效": ["动画"],
    "动画": ["动效"],
    "前端": ["前台"],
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
})

# Field weights: name / keywords / trigger > description.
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


def _resolve_paths(
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> tuple[Path, Path, Path, Path]:
    """Paths, overridable by env vars so tests can point at fixtures.

    Env vars (read on every call, not cached at import): AGENT_SKILLS_DIR,
    AGENT_CUSTOM_SKILLS_DIR, AGENT_BILINGUAL_JSON, AGENT_REFINED_JSON.
    Explicit arguments win over env vars, which win over defaults.
    """
    return (
        Path(skills_dir) if skills_dir is not None
        else Path(os.environ.get("AGENT_SKILLS_DIR", SKILLS_DIR)),
        Path(custom_dir) if custom_dir is not None
        else Path(os.environ.get("AGENT_CUSTOM_SKILLS_DIR", CUSTOM_SKILLS_DIR)),
        Path(bilingual_path) if bilingual_path is not None
        else Path(os.environ.get("AGENT_BILINGUAL_JSON", BILINGUAL_JSON)),
        Path(refined_path) if refined_path is not None
        else Path(os.environ.get("AGENT_REFINED_JSON", REFINED_JSON)),
    )


def _strip_frontmatter(text: str) -> tuple[str, str]:
    """Return (frontmatter, body). Frontmatter is '' when absent."""
    m = _FRONTMATTER_RE.match(text)
    if m:
        return m.group(1), text[m.end():]
    return "", text


def _parse_trigger_line(text: str) -> str:
    """Only an explicit `Trigger:` line — no fallback paragraph.

    The fallback paragraph in _parse_trigger is fine for display, but
    for scoring it is usually an arbitrary Overview sentence that
    happens to contain query words and drowns the real signal.
    """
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
    # Fallback: first non-heading, non-empty line, truncated.
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:200]
    return ""


def _parse_summary(text: str) -> str:
    """One-line usage for a local SKILL.md: frontmatter description,
    else Trigger:, else the first paragraph. Truncated to 120 chars."""
    frontmatter, body = _strip_frontmatter(text)
    if frontmatter:
        m = _DESC_RE.search(frontmatter)
        if m:
            val = m.group(1).strip()
            # Block scalars (>, |, >-, …) put the text on following
            # lines — the marker alone is not a summary.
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
    if not _NAME_RE.match(name):
        raise SkillError("invalid_skill_name", f"invalid skill name: {name!r}")
    base = Path(skills_dir).resolve()
    path = (base / name / "SKILL.md").resolve()
    # No traversal: the file must live directly under skills/<name>/.
    if path.parent != base / name or not path.is_file():
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    return name, path.read_text(encoding="utf-8")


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


def _scan_local_dir(base: Path, layer: str) -> list[dict]:
    """Internal candidates for one on-disk layer (A or B).

    Each candidate carries `_fields` (weighted searchable text) which
    `find_skills` strips before returning — summaries only.
    """
    base = Path(base)
    if not base.is_dir():
        return []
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
                # Deliberately NOT the SKILL.md body: searching 800
                # chars of body lets generic skills outscore specific
                # ones on stray word matches. Name/trigger/summary
                # is what discovery should rank on.
                "description": "",
                "description_en": "",
                "source": "",
            },
        })
    return out


_CATALOG_CACHE: dict[str, tuple[float, int, list[dict]]] = {}


def _load_catalog_entries(
    bilingual_path: Path, refined_path: Path
) -> list[dict]:
    """Load Layer C once per (path, mtime, size); overlay refined on bilingual.

    Returns raw catalog dicts keyed by id, with the refined fields
    merged in when present. Missing files -> [] (catalog just empty).
    """
    key_parts: list[str] = []
    for p in (bilingual_path, refined_path):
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
                # Refined overlays bilingual: only fill/overwrite with
                # non-empty refined values.
                for k, v in entry.items():
                    if v not in (None, "", [], {}):
                        by_id[sid][k] = v
    # Direct-use index fallback: keywords / disk_path / zh description.
    try:
        index = json.loads(DIRECT_INDEX_JSON.read_text(encoding="utf-8"))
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
        out.append({
            "layer": "catalog",
            "name": name,
            "usage": usage,
            "path": disk_path or f"github-skills/{sid}",
            "category": str(e.get("category_refined") or e.get("category") or ""),
            "func": str(e.get("func") or ""),
            "_fields": {
                "name": f"{name} {sid}",
                "keywords": " ".join(str(k) for k in keywords),
                "trigger": "",
                "category": f"{e.get('category_refined') or ''} {e.get('category') or ''} {e.get('func') or ''}",
                "usage_zh": zh,
                "description": str(e.get("description") or ""),
                # Truncated English: the full refined text is long
                # enough that stray word matches drown the signal.
                "description_en": en[:400],
                "source": str(e.get("source") or ""),
            },
            "_entry": e,
        })
    return out


def _tokenize_query(query: str) -> list[str]:
    """Query -> expanded search tokens (deduped, order kept).

    English words, whole Chinese runs + their 2-char grams, plus
    synonym expansions in both directions. Single Chinese chars and
    1–2 letter English words are dropped (too noisy to match on).
    """
    q = (query or "").lower().strip()
    if not q:
        return []
    tokens: list[str] = []

    def _add(t: str) -> None:
        t = t.strip()
        if t and t not in tokens:
            tokens.append(t)

    for word in _EN_WORD_RE.findall(q):
        if len(word) >= 3:
            _add(word)
            for zh in _EN_ZH.get(word, []):
                _add(zh)
    for run in _ZH_RUN_RE.findall(q):
        _add(run)
        for i in range(len(run) - 1):
            _add(run[i:i + 2])
        for zh_key, ens in _ZH_EN.items():
            if zh_key in run:
                _add(zh_key)
                for en in ens:
                    _add(en)
                for syn in _ZH_SYNONYMS.get(zh_key, []):
                    _add(syn)
    return tokens


def _score(fields: dict[str, str], tokens: list[str]) -> float:
    score = 0.0
    matched: set[str] = set()
    lowered = {k: (v or "").lower() for k, v in fields.items()}
    name_tokens = set(re.split(r"[-_\s]+", lowered.get("name", ""))) - {""}
    for tok in tokens:
        if not tok:
            continue
        tok_weight = 0.5 if len(tok) == 2 and _ZH_RUN_RE.fullmatch(tok) else 1.0
        for field, weight in _FIELD_WEIGHTS.items():
            hay = lowered.get(field, "")
            if field == "name":
                # Name matching is token-boundary, not raw substring:
                # "writer" must not match "rewriter", and "write"
                # must not match "writer" by accident of spelling.
                # A query part equal to, or a >=4-char prefix of, a
                # hyphen-token counts; a bare substring counts little.
                parts = [p for p in re.split(r"[-_\s]+", tok) if p]
                if any(
                    p == nt or (len(p) >= 4 and nt.startswith(p))
                    for p in parts for nt in name_tokens
                ):
                    score += weight * tok_weight
                    matched.add(tok)
                elif tok in hay:
                    score += weight * tok_weight * 0.3
                    matched.add(tok)
                continue
            if tok in hay:
                score += weight * tok_weight
                matched.add(tok)
        # Exact name-token hit (e.g. query "react" vs skill
        # "frontend-react") is worth more than a substring hit.
        if tok in name_tokens:
            score += 5.0
    if matched:
        score += 2.0 * len(matched)
    return round(score, 2)


def find_skills(
    query: str,
    top: int = 10,
    layer: str = "all",
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> list[dict]:
    """Unified three-layer discovery.

    `layer`: all | local (A+B) | catalog (C). Returns at most `top`
    summaries — {layer, name, usage, path, score, category?, func?} —
    sorted by score, then Layer A > B > C. Never returns bodies and
    never returns the whole catalog.
    """
    if layer not in ("all", "local", "catalog"):
        raise SkillError("invalid_layer", f"unknown layer: {layer!r}")
    top = max(1, min(int(top), 50))
    tokens = _tokenize_query(query)
    if not tokens:
        return []
    core_dir, local_dir, bi_path, ref_path = _resolve_paths(
        skills_dir, custom_dir, bilingual_path, refined_path
    )
    candidates: list[dict] = []
    if layer in ("all", "local"):
        candidates += _scan_local_dir(core_dir, "core")
        candidates += _scan_local_dir(local_dir, "local")
    if layer in ("all", "catalog"):
        candidates += _catalog_candidates(bi_path, ref_path)

    scored: list[dict] = []
    for c in candidates:
        s = _score(c["_fields"], tokens)
        if s <= 0:
            continue
        summary = {
            "layer": c["layer"],
            "name": c["name"],
            "usage": c["usage"],
            "path": c["path"],
            "score": s,
        }
        if c.get("category"):
            summary["category"] = c["category"]
        if c.get("func"):
            summary["func"] = c["func"]
        scored.append((s, _LAYER_PRIORITY[c["layer"]], c["name"], summary))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))

    # Dedupe by name across layers, keeping the higher-priority layer.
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


def load_skill(
    name: str,
    skills_dir: Path | None = None,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> dict:
    """Load a skill in full, Layer A -> B -> C.

    A/B return their SKILL.md verbatim. C first tries the entry's
    `disk_path` file under the workspace; otherwise it returns the
    synthesised text from the catalog entry (zh + full English).
    Extra keys vs the old return: `layer` and `path`.
    """
    core_dir, local_dir, bi_path, ref_path = _resolve_paths(
        skills_dir, custom_dir, bilingual_path, refined_path
    )
    # Layer A — core (strict name, as before).
    try:
        _, text = _read_skill_file(name, core_dir)
        return {"name": name, "trigger": _parse_trigger(text), "content": text,
                "layer": "core", "path": f"skills/{name}/SKILL.md"}
    except SkillError as exc:
        if exc.code == "invalid_skill_name":
            # Still allow a catalog lookup by exact id (some catalog
            # ids contain '_' or '.'), but never a traversal.
            if ".." in name or name.startswith(("/", "\\")) or "\\" in name:
                raise
        elif exc.code != "skill_not_found":
            raise
    # Layer B — local custom-skills.
    if _NAME_RE.match(name) or _PROMOTE_NAME_RE.match(name):
        try:
            _, text = _read_skill_file(name, local_dir)
            return {"name": name, "trigger": _parse_summary(text), "content": text,
                    "layer": "local", "path": f"custom-skills/{name}/SKILL.md"}
        except SkillError as exc:
            if exc.code not in ("skill_not_found", "invalid_skill_name"):
                raise
    # Layer C — catalog by exact id/name.
    if ".." in name or name.startswith(("/", "\\")):
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    entry = _catalog_entry_for(name, bi_path, ref_path)
    if entry is None:
        raise SkillError("skill_not_found", f"no skill named {name!r}")
    disk_path = str(entry.get("disk_path") or "")
    if disk_path:
        candidate = (WORKSPACE_ROOT / disk_path).resolve()
        base = (WORKSPACE_ROOT / "custom-skills").resolve()
        if str(candidate).startswith(str(base)) and candidate.is_file():
            text = candidate.read_text(encoding="utf-8", errors="ignore")
            return {"name": str(entry.get("name") or name),
                    "trigger": _parse_summary(text), "content": text,
                    "layer": "catalog", "path": disk_path}
    content = _synthesise_catalog_content(entry)
    zh = str(entry.get("description_zh_refined") or entry.get("description_zh") or "")
    return {"name": str(entry.get("name") or name),
            "trigger": (zh or content.splitlines()[0])[:120],
            "content": content, "layer": "catalog",
            "path": f"github-skills/{entry.get('id') or name}"}


def promote_skill(
    name: str,
    custom_dir: Path | None = None,
    bilingual_path: Path | None = None,
    refined_path: Path | None = None,
) -> dict:
    """Save a catalog skill into ~/workspace/custom-skills/<name>/SKILL.md.

    Content preference: the entry's `disk_path` file verbatim when it
    exists (that is the real SKILL.md), otherwise the synthesised
    catalog text. Names with '/', '.' or '..' are refused — a promoted
    skill must be a plain directory name. Returns
    {name, path, layer: 'local', created: bool, source_layer}.
    Already-local skills are a no-op returning their existing path.
    """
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
        base = (WORKSPACE_ROOT / "custom-skills").resolve()
        if str(candidate).startswith(str(base)) and candidate.is_file():
            content = candidate.read_text(encoding="utf-8", errors="ignore")
    if content is None:
        content = _synthesise_catalog_content(entry)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"name": name, "path": f"custom-skills/{name}/SKILL.md",
            "layer": "local", "created": True, "source_layer": source_layer}


_REF_DIRS = ("references", "scripts")


def load_ref(name: str, ref: str, skills_dir: Path = SKILLS_DIR) -> dict:
    """Execution stage (§8): load one supporting file of a skill.

    `ref` must be a relative path starting with `references/` or
    `scripts/` — no absolute paths, no `..`, no escaping the skill
    directory. The file is returned as text; nothing is executed.
    """
    if not _NAME_RE.match(name):
        raise SkillError("invalid_skill_name", f"invalid skill name: {name!r}")
    if not ref or ref.startswith("/") or "\\" in ref:
        raise SkillError("invalid_ref", f"invalid ref path: {ref!r}")
    parts = ref.split("/")
    if len(parts) < 2 or parts[0] not in _REF_DIRS or any(p in ("", ".", "..") for p in parts):
        raise SkillError(
            "invalid_ref", f"ref must live under references/ or scripts/: {ref!r}"
        )
    base = (Path(skills_dir) / name).resolve()
    path = (base / ref).resolve()
    if not str(path).startswith(str(base)) or not path.is_file():
        raise SkillError("ref_not_found", f"no such ref in skill {name!r}: {ref!r}")
    return {"name": name, "ref": ref, "content": path.read_text(encoding="utf-8")}


def match_skills(query: str | None, skills_dir: Path = SKILLS_DIR) -> list[dict]:
    """Discovery matching: which skills fit the current task?

    Any whitespace-separated token of the query that appears in a
    skill's name or trigger counts as a match. No query returns all
    skills. Summaries only — never the SKILL.md body.
    (Layer A only, by design: `learn context` must stay small.
    Cross-layer search is `find_skills`.)
    """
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
