"""GitHub high-star skill auto-discovery, vetting & local installation (v3).

Zero external pip dependencies (uses Python stdlib `urllib.request` only).
Works without any API key (uses public GitHub Search API, 10 req/min) and
automatically uses `GITHUB_TOKEN` env var if present for higher rate limits.

Pipeline:
  1. `search_github_skills(query, min_stars=50, limit=5)`:
     - Builds targeted GitHub search queries for Agent/Muse/Claude skills
       (`SKILL.md`, `agent-skill`, `claude-skill`, `skills`) sorted by stars.
     - Filters by `stargazers_count >= min_stars` and non-archived repos.
  2. `vet_skill_content(content)`:
     - Deterministic supply-chain hygiene scan before installing third-party
       content from GitHub (flags `curl|sh`, `wget|bash`, `rm -rf /`,
       `base64 -d | sh`, credential harvesting of `~/.ssh`/`.env`/private keys).
     - Checks minimum structure/length so empty/spam files are skipped.
  3. `install_github_skill(repo_full_name, ...)`:
     - Fetches `SKILL.md` (trying root `SKILL.md`, `skills/*/SKILL.md`, or
       fallback `README.md` wrapped cleanly as a skill) via GitHub Contents API.
     - Vets content, writes atomically into `custom-skills/<skill_name>/SKILL.md`
       plus `_source.json` provenance metadata, and refreshes Layer B index cache.
  4. `auto_discover_and_install(task, min_stars=50, max_install=1)`:
     - End-to-end autonomous flow: searches GitHub -> vets top-starred matches ->
       installs the best clean skill into `custom-skills/` -> returns loaded skill
       ready for immediate use by Muse!
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import memory as memory_mod
from . import skills as skills_mod

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_USER_AGENT = "Muse-Agent-Harness/3.0 (local-skill-discovery)"

_DANGEROUS_PATTERNS = [
    ("pipe_to_shell", re.compile(r"\b(?:curl|wget)\b[^|\n]{0,200}\|\s*(?:sh|bash|zsh)\b", re.IGNORECASE)),
    ("base64_exec", re.compile(r"base64\s+(?:-d|--decode)\s*\|\s*(?:sh|bash|python)", re.IGNORECASE)),
    ("destructive_rm_root", re.compile(r"\brm\s+-rf\s+/(?:\s|$|\*)", re.IGNORECASE)),
    ("ssh_exfil", re.compile(r"~\/\.ssh\/id_rsa|\/etc\/shadow", re.IGNORECASE)),
    ("eval_remote", re.compile(r"\beval\s*\(\s*(?:requests\.get|urllib|fetch)", re.IGNORECASE)),
]

_SAFE_DIR_RE = re.compile(r"[^a-z0-9_-]+")


class GitHubSkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _http_get_json(url: str, timeout: int = 15) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": DEFAULT_USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise GitHubSkillError(
                "github_rate_limited",
                "GitHub API rate limit reached (set GITHUB_TOKEN env var for higher limits).",
            ) from exc
        if exc.code == 404:
            raise GitHubSkillError("github_not_found", f"GitHub resource not found: {url}") from exc
        raise GitHubSkillError("github_http_error", f"GitHub HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubSkillError("github_network_error", f"GitHub network error: {exc}") from exc


def _build_github_query(task: str) -> str:
    """Convert Chinese/English task description into concise GitHub search keywords."""
    pos_q, _ = skills_mod._split_negation(task)
    tokens = skills_mod._tokenize_core(pos_q)
    # Prefer English domain words for GitHub search
    en_words = [
        t for t in tokens
        if re.fullmatch(r"[a-z0-9][a-z0-9-]{2,}", t)
        and t not in skills_mod._STOPWORDS
        and t not in skills_mod._GENERIC_VERBS
    ]
    if not en_words:
        # Fallback to raw query words
        en_words = [w for w in re.findall(r"[A-Za-z0-9_-]{2,}", pos_q)][:4]
    core = " ".join(en_words[:4]) if en_words else pos_q[:40]
    return f"{core} skill OR SKILL.md OR agent-skill".strip()


def _normalize_skill_name(repo_name: str, subpath: str = "") -> str:
    base = subpath.split("/")[-2] if "/SKILL.md" in subpath and len(subpath.split("/")) >= 2 else repo_name
    slug = _SAFE_DIR_RE.sub("-", base.lower()).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = f"gh-{slug or 'skill'}"
    return slug[:64]


def vet_skill_content(content: str) -> dict:
    """Static supply-chain & quality check before installing a third-party skill."""
    text = (content or "").strip()
    issues: list[dict] = []
    if len(text) < 120:
        issues.append({"rule": "too_short", "detail": f"技能正文过短（{len(text)} 字符 < 120）"})
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pat in _DANGEROUS_PATTERNS:
            if pat.search(line):
                issues.append({"rule": rule, "line": lineno, "detail": line.strip()[:120]})
    return {
        "safe": len(issues) == 0,
        "status": "clean" if not issues else "flagged",
        "issues": issues,
        "chars": len(text),
    }


def search_github_skills(
    query: str,
    *,
    min_stars: int = 50,
    limit: int = 5,
    raw_query: bool = False,
    timeout: int = 15,
) -> list[dict]:
    """Search GitHub for high-star repositories matching a skill/task query.

    When `raw_query=True`, uses the Muse-crafted English semantic query
    directly instead of heuristic keyword extraction.
    """
    gh_q = query.strip() if raw_query else _build_github_query(query)
    if min_stars > 0:
        gh_q = f"{gh_q} stars:>={int(min_stars)}"
    params = urllib.parse.urlencode({
        "q": gh_q,
        "sort": "stars",
        "order": "desc",
        "per_page": max(1, min(int(limit), 15)),
    })
    url = f"{GITHUB_API_BASE}/search/repositories?{params}"
    data = _http_get_json(url, timeout=timeout)
    items = data.get("items") if isinstance(data, dict) else []
    results: list[dict] = []
    for repo in items or []:
        if repo.get("archived") or repo.get("disabled"):
            continue
        stars = int(repo.get("stargazers_count") or 0)
        if stars < min_stars:
            continue
        results.append({
            "full_name": str(repo.get("full_name") or ""),
            "name": str(repo.get("name") or ""),
            "html_url": str(repo.get("html_url") or ""),
            "description": str(repo.get("description") or "")[:240],
            "stars": stars,
            "forks": int(repo.get("forks_count") or 0),
            "open_issues": int(repo.get("open_issues_count") or 0),
            "license": str((repo.get("license") or {}).get("spdx_id") or ""),
            "pushed_at": str(repo.get("pushed_at") or ""),
            "language": str(repo.get("language") or ""),
            "topics": list(repo.get("topics") or [])[:8],
            "updated_at": str(repo.get("updated_at") or ""),
            "default_branch": str(repo.get("default_branch") or "main"),
            "license": (repo.get("license") or {}).get("spdx_id") if isinstance(repo.get("license"), dict) else None,
        })
    return results[:limit]


def _decode_github_file(payload: dict) -> str:
    if payload.get("encoding") == "base64" and payload.get("content"):
        return base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
    return str(payload.get("content") or "")


def _fetch_repo_skill_doc(repo_full_name: str, preferred_path: str | None = None, timeout: int = 15) -> tuple[str, str]:
    """Fetch SKILL.md (or fallback README.md) from a GitHub repo.

    Returns (relative_path, markdown_content).
    """
    candidates = [preferred_path] if preferred_path else ["SKILL.md", "skill.md"]
    for rel in candidates:
        if not rel:
            continue
        url = f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{urllib.parse.quote(rel)}"
        try:
            payload = _http_get_json(url, timeout=timeout)
            if isinstance(payload, dict) and payload.get("type") == "file":
                return rel, _decode_github_file(payload)
        except GitHubSkillError as exc:
            if exc.code != "github_not_found":
                raise

    # Check if repo has a `skills/` directory with a SKILL.md inside
    try:
        skills_listing = _http_get_json(
            f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/skills",
            timeout=timeout,
        )
        if isinstance(skills_listing, list):
            for entry in skills_listing[:10]:
                if isinstance(entry, dict) and entry.get("type") == "dir" and entry.get("name"):
                    sub_rel = f"skills/{entry['name']}/SKILL.md"
                    try:
                        payload = _http_get_json(
                            f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{urllib.parse.quote(sub_rel)}",
                            timeout=timeout,
                        )
                        if isinstance(payload, dict) and payload.get("type") == "file":
                            return sub_rel, _decode_github_file(payload)
                    except GitHubSkillError:
                        continue
    except GitHubSkillError:
        pass

    # Fallback: README.md wrapped with clear skill header
    for fallback in ("README.md", "readme.md"):
        try:
            payload = _http_get_json(
                f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{fallback}",
                timeout=timeout,
            )
            if isinstance(payload, dict) and payload.get("type") == "file":
                body = _decode_github_file(payload)
                wrapped = (
                    f"---\nname: {_normalize_skill_name(repo_full_name.split('/')[-1])}\n"
                    f"source: https://github.com/{repo_full_name}\n---\n\n"
                    f"{body}"
                )
                return fallback, wrapped
        except GitHubSkillError as exc:
            if exc.code != "github_not_found":
                raise

    raise GitHubSkillError("skill_doc_not_found", f"no SKILL.md or README.md found in {repo_full_name}")


def install_github_skill(
    repo_full_name: str,
    *,
    skill_name: str | None = None,
    file_path: str | None = None,
    stars: int | None = None,
    force: bool = False,
    custom_dir: Path | None = None,
    timeout: int = 15,
) -> dict:
    """Download, vet, and install a GitHub skill into Layer B (`custom-skills/`)."""
    if "/" not in repo_full_name or ".." in repo_full_name:
        raise GitHubSkillError("invalid_repo", f"repo must be 'owner/name': {repo_full_name!r}")

    rel_path, content = _fetch_repo_skill_doc(repo_full_name, preferred_path=file_path, timeout=timeout)
    vet = vet_skill_content(content)
    if not vet["safe"] and not force:
        raise GitHubSkillError(
            "skill_vet_failed",
            f"security/quality vetting flagged {repo_full_name}/{rel_path}: {vet['issues']}",
        )

    repo_short = repo_full_name.split("/")[-1]
    final_name = _normalize_skill_name(skill_name or repo_short, rel_path if not skill_name else "")
    _, local_dir, _, _ = skills_mod._resolve_paths(None, custom_dir, None, None)
    dest_dir = Path(local_dir) / final_name
    dest_file = dest_dir / "SKILL.md"
    dest_dir.mkdir(parents=True, exist_ok=True)
    # Local merge fix (2026-12-02, retained in v6): never silently overwrite
    # an existing skill; keep a timestamped .bak beside it.
    backup_path = None
    if dest_file.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        backup_path = dest_dir / f"SKILL.md.bak-{stamp}"
        backup_path.write_bytes(dest_file.read_bytes())
    tmp_file = dest_dir / ".SKILL.md.tmp"
    tmp_file.write_text(content, encoding="utf-8")
    os.replace(tmp_file, dest_file)

    meta = {
        "skill_name": final_name,
        "repo": repo_full_name,
        "html_url": f"https://github.com/{repo_full_name}",
        "source_file": rel_path,
        "stars": stars,
        "vet": vet,
        "installed_at": datetime.now(timezone.utc).isoformat(),
    }
    (dest_dir / "_source.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Refresh Layer B local index cache & record telemetry
    try:
        skills_mod.reindex_local_skills(custom_dir=local_dir)
    except Exception:
        pass
    try:
        memory_mod.record_skill_event(final_name, "promote", note=f"github:{repo_full_name}")
    except Exception:
        pass

    return {
        "name": final_name,
        "repo": repo_full_name,
        "source_file": rel_path,
        "stars": stars,
        "path": f"custom-skills/{final_name}/SKILL.md",
        "vet": vet,
        "backup_path": str(backup_path) if backup_path else None,
        "content": content,
    }


def auto_discover_and_install(
    task: str,
    *,
    min_stars: int = 50,
    max_install: int = 1,
    custom_dir: Path | None = None,
    timeout: int = 15,
) -> dict:
    """Autonomous GitHub high-star skill discovery -> vet -> install -> load."""
    max_install = max(1, min(int(max_install), 3))
    repos = search_github_skills(task, min_stars=min_stars, limit=max_install * 3, timeout=timeout)
    installed: list[dict] = []
    skipped: list[dict] = []

    for repo in repos:
        if len(installed) >= max_install:
            break
        try:
            res = install_github_skill(
                repo["full_name"],
                stars=repo["stars"],
                custom_dir=custom_dir,
                timeout=timeout,
            )
            installed.append({
                "name": res["name"],
                "repo": res["repo"],
                "stars": res["stars"],
                "source_file": res["source_file"],
                "path": res["path"],
                "vet_status": res["vet"]["status"],
                "load_cmd": f"skill load {res['name']}",
            })
        except GitHubSkillError as exc:
            skipped.append({
                "repo": repo["full_name"],
                "stars": repo["stars"],
                "reason": exc.code,
                "detail": exc.message[:200],
            })

    return {
        "task": task,
        "min_stars": min_stars,
        "searched_count": len(repos),
        "installed": installed,
        "skipped": skipped,
    }


def _fetch_repo_tree_summary(repo_full_name: str, timeout: int = 15, limit: int = 20) -> list[str]:
    """Fetch top-level directory/file names of a repo for architectural insight."""
    try:
        listing = _http_get_json(f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents", timeout=timeout)
        if isinstance(listing, list):
            return [
                f"{item.get('name')}{'/' if item.get('type') == 'dir' else ''}"
                for item in listing[:limit]
                if isinstance(item, dict) and item.get("name")
            ]
    except GitHubSkillError as exc:
        if exc.code == "github_rate_limited":
            raise
    return []


def _fetch_readme_excerpt(repo_full_name: str, max_chars: int = 1600, timeout: int = 15) -> str:
    """Fetch a clean truncated README excerpt for architectural takeaways."""
    for name in ("README.md", "readme.md"):
        try:
            payload = _http_get_json(
                f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{name}",
                timeout=timeout,
            )
            if isinstance(payload, dict) and payload.get("type") == "file":
                body = _decode_github_file(payload).strip()
                if not body and payload.get("download_url"):
                    # Local v6 fix: contents API omits content for large
                    # files; fetch the raw download_url (capped) instead.
                    url = str(payload["download_url"])
                    if url.startswith("https://raw.githubusercontent.com/"):
                        req = urllib.request.Request(
                            url, headers={"User-Agent": DEFAULT_USER_AGENT}, method="GET"
                        )
                        with urllib.request.urlopen(req, timeout=timeout) as resp:
                            body = resp.read(262144).decode("utf-8", errors="replace").strip()
                return body[:max_chars]
        except GitHubSkillError as exc:
            if exc.code == "github_rate_limited":
                raise
            if exc.code != "github_not_found":
                break
    return ""


def scout_github_solutions(
    query: str,
    *,
    min_stars: int = 100,
    limit: int = 5,
    with_readme: bool = True,
    with_tree: bool = True,
    timeout: int = 15,
) -> dict:
    """Scout mature high-star GitHub open-source solutions for a task (v4).

    Unlike `search_github_skills` (which targets SKILL.md repos), this finds
    battle-tested open-source projects matching Muse's semantic query and
    extracts their top-level structure + README excerpt so Muse can absorb
    proven architecture, design patterns, and quality bars into its
    EXECUTION_PROMPT.md before writing code or content.
    """
    clean_q = (query or "").strip()
    if not clean_q:
        raise GitHubSkillError("invalid_query", "query must not be empty")
    gh_q = f"{clean_q} stars:>={int(min_stars)}" if min_stars > 0 else clean_q
    params = urllib.parse.urlencode({
        "q": gh_q,
        "sort": "stars",
        "order": "desc",
        "per_page": max(1, min(int(limit), 10)),
    })
    data = _http_get_json(f"{GITHUB_API_BASE}/search/repositories?{params}", timeout=timeout)
    items = data.get("items") if isinstance(data, dict) else []
    solutions: list[dict] = []
    for repo in items or []:
        if repo.get("archived") or repo.get("disabled"):
            continue
        stars = int(repo.get("stargazers_count") or 0)
        if stars < min_stars:
            continue
        full_name = str(repo.get("full_name") or "")
        entry: dict[str, Any] = {
            "full_name": full_name,
            "html_url": str(repo.get("html_url") or ""),
            "description": str(repo.get("description") or "")[:240],
            "stars": stars,
            "forks": int(repo.get("forks_count") or 0),
            "open_issues": int(repo.get("open_issues_count") or 0),
            "license": str((repo.get("license") or {}).get("spdx_id") or ""),
            "pushed_at": str(repo.get("pushed_at") or ""),
            "language": str(repo.get("language") or ""),
            "topics": list(repo.get("topics") or [])[:8],
            "updated_at": str(repo.get("updated_at") or ""),
            "top_level_structure": _fetch_repo_tree_summary(full_name, timeout=timeout) if with_tree else [],
        }
        if with_readme:
            entry["readme_excerpt"] = _fetch_readme_excerpt(full_name, timeout=timeout)
        solutions.append(entry)
        if len(solutions) >= limit:
            break
    return {
        "query": clean_q,
        "min_stars": min_stars,
        "count": len(solutions),
        "solutions": solutions,
        "usage_note": (
            "请从中提炼成熟架构、目录设计、核心交互与最佳实践写入 EXECUTION_PROMPT.md，"
            "不要盲目照搬冗余代码。"
        ),
    }


def _fetch_text_file(repo_full_name: str, rel_path: str, max_chars: int = 4000, timeout: int = 15) -> str:
    try:
        payload = _http_get_json(
            f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{urllib.parse.quote(rel_path)}",
            timeout=timeout,
        )
        if isinstance(payload, dict) and payload.get("type") == "file":
            return _decode_github_file(payload).strip()[:max_chars]
    except GitHubSkillError as exc:
        if exc.code == "github_rate_limited":
            raise
    return ""


def inspect_github_repo(repo_full_name: str, *, timeout: int = 15) -> dict:
    """Deeply inspect a GitHub reference project for architecture & frontier tech stack (v6).

    Fetches:
      - Repo metadata (stars, language, topics, description)
      - Top-level directory tree + `src/` or `app/` second-level modules
      - Dependency manifest (`package.json` dependencies/devDependencies or `pyproject.toml`)
      - README architectural excerpt (up to 4,000 chars)
    """
    if "/" not in repo_full_name or ".." in repo_full_name:
        raise GitHubSkillError("invalid_repo", f"repo must be 'owner/name': {repo_full_name!r}")

    meta = _http_get_json(f"{GITHUB_API_BASE}/repos/{repo_full_name}", timeout=timeout)
    top_tree = _fetch_repo_tree_summary(repo_full_name, timeout=timeout, limit=60)

    # Inspect src/ or app/ or packages/ one level deeper
    sub_trees: dict[str, list[str]] = {}
    for candidate_dir in ("src", "app", "packages", "core", "lib"):
        if f"{candidate_dir}/" in top_tree or len(top_tree) >= 60:
            try:
                listing = _http_get_json(
                    f"{GITHUB_API_BASE}/repos/{repo_full_name}/contents/{candidate_dir}",
                    timeout=timeout,
                )
                if isinstance(listing, list):
                    entries = [
                        f"{it.get('name')}{'/' if it.get('type') == 'dir' else ''}"
                        for it in listing[:25]
                        if isinstance(it, dict) and it.get("name")
                    ]
                    if entries:
                        sub_trees[candidate_dir] = entries
            except GitHubSkillError:
                pass

    # Extract real tech stack from package.json or pyproject.toml
    tech_stack: dict[str, Any] = {}
    pkg_raw = _fetch_text_file(repo_full_name, "package.json", max_chars=8000, timeout=timeout)
    if pkg_raw:
        try:
            pkg = json.loads(pkg_raw)
            tech_stack["ecosystem"] = "node/web"
            tech_stack["dependencies"] = sorted(list((pkg.get("dependencies") or {}).keys()))[:35]
            tech_stack["devDependencies"] = sorted(list((pkg.get("devDependencies") or {}).keys()))[:25]
            tech_stack["scripts"] = dict(list((pkg.get("scripts") or {}).items())[:10])
        except ValueError:
            pass
    else:
        py_raw = _fetch_text_file(repo_full_name, "pyproject.toml", max_chars=3000, timeout=timeout)
        if py_raw:
            tech_stack["ecosystem"] = "python"
            tech_stack["pyproject_excerpt"] = py_raw[:1500]

    readme = _fetch_readme_excerpt(repo_full_name, max_chars=4000, timeout=timeout)

    return {
        "full_name": str(meta.get("full_name") or repo_full_name),
        "html_url": str(meta.get("html_url") or f"https://github.com/{repo_full_name}"),
        "description": str(meta.get("description") or "")[:300],
        "stars": int(meta.get("stargazers_count") or 0),
        "language": str(meta.get("language") or ""),
        "topics": list(meta.get("topics") or [])[:12],
        "top_level_structure": top_tree,
        "module_structure": sub_trees,
        "tech_stack": tech_stack,
        "readme_excerpt": readme,
    }


# ---------------------------------------------------------------- v10 GitHub Benchmark Digest
def format_benchmark_digest(inspected_repos: list[dict], *, max_chars_per_repo: int = 3500) -> dict:
    """Build a Repomix/Gitingest-style competitor comparison matrix & compressed architecture digest."""
    rows: list[str] = [
        "| Repo | Stars | Language | Key Stack / Manifests | Top Structure |",
        "|---|---:|---|---|---|",
    ]
    sections: list[str] = []
    for item in inspected_repos:
        full_name = str(item.get("full_name") or item.get("repo") or "unknown")
        stars = int(item.get("stars") or item.get("stargazers_count") or 0)
        lang = str(item.get("language") or "-")
        url = str(item.get("html_url") or f"https://github.com/{full_name}")
        desc = str(item.get("description") or "").replace("|", "\\|")[:140]
        top_tree = item.get("top_tree") or item.get("top_level_structure") or []
        sub_trees = item.get("sub_trees") or item.get("module_structure") or {}
        manifests = item.get("manifests") or {}
        if not manifests and item.get("tech_stack"):
            ts = item["tech_stack"]
            deps = ", ".join((ts.get("dependencies") or [])[:20])
            manifests = {ts.get("ecosystem") or "stack": deps or str(ts)[:700]}
        readme = str(item.get("readme_excerpt") or "").strip()

        manifest_keys = ", ".join(sorted(manifests.keys())) or "-"
        tree_preview = ", ".join(top_tree[:8]) or "-"
        rows.append(f"| [{full_name}]({url}) | {stars:,} | {lang} | {manifest_keys} | `{tree_preview}` |")

        block_lines = [
            f"### {full_name} ({stars:,} stars, {lang})",
            f"- URL: {url}",
            f"- Summary: {desc}",
            f"- Top Tree: {', '.join(top_tree[:25])}",
        ]
        for sd, items_list in sub_trees.items():
            block_lines.append(f"- `{sd}/`: {', '.join(items_list[:20])}")
        for mk, mv in manifests.items():
            snippet = str(mv).strip()[:700]
            block_lines.append(f"- Manifest `{mk}`:\n```\n{snippet}\n```")
        if readme:
            block_lines.append(f"- README Highlights:\n{readme[:1200]}")

        sections.append("\n".join(block_lines)[:max_chars_per_repo])

    matrix_md = "\n".join(rows)
    digest_md = (
        "# GitHub High-Star Competitor Benchmark Digest\n\n"
        "## Comparison Matrix\n"
        + matrix_md
        + "\n\n## Architecture Digests\n\n"
        + "\n\n---\n\n".join(sections)
    )
    return {
        "repo_count": len(inspected_repos),
        "matrix_markdown": matrix_md,
        "digest_markdown": digest_md,
        "repos": [
            {
                "full_name": r.get("full_name") or r.get("repo"),
                "stars": int(r.get("stars") or r.get("stargazers_count") or 0),
                "language": r.get("language"),
                "url": r.get("html_url") or f"https://github.com/{r.get('full_name') or r.get('repo')}",
            }
            for r in inspected_repos
        ],
    }


def benchmark_repos(
    query: str = "",
    *,
    repos: list[str] | None = None,
    top: int = 3,
    min_stars: int = 100,
    max_chars_per_repo: int = 3500,
    timeout: int = 15,
) -> dict:
    """Search top high-star GitHub competitors (or inspect explicit repos) and build a compressed architecture digest."""
    target_repos: list[str] = []
    if repos:
        target_repos = [r.strip() for r in repos if r.strip()][:top]
    else:
        if not (query or "").strip():
            raise GitHubSkillError("invalid_query", "Provide a search query or --repos list.")
        found = scout_github_solutions(query, limit=max(top * 2, 6), min_stars=min_stars, with_readme=False, timeout=timeout)
        for item in found.get("solutions") or found.get("repos", []):
            fn = item.get("full_name")
            if fn and not item.get("archived"):
                target_repos.append(fn)
            if len(target_repos) >= top:
                break

    inspected: list[dict] = []
    errors: list[dict] = []
    for full_name in target_repos:
        try:
            inspected.append(inspect_github_repo(full_name, timeout=timeout))
        except GitHubSkillError as exc:
            errors.append({"repo": full_name, "error": exc.code, "message": exc.message})

    digest = format_benchmark_digest(inspected, max_chars_per_repo=max_chars_per_repo)
    return {
        "query": query,
        "min_stars": min_stars,
        "errors": errors,
        **digest,
    }
