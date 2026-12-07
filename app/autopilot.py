"""Muse Autopilot — full-automation Idea-to-Ship launcher, GitHub auto-skill & verify (v3).

v3 upgrades:
1. `autopilot_start(..., auto_github=False, min_stars=50)`:
   - Fast pooled local `pick_skills()` (single-pass across 3 angles).
   - When `auto_github=True` and local `picked_skills` has no `high`-confidence
     match, automatically searches GitHub for high-star skills, vets them,
     downloads & installs the best clean skill into `custom-skills/`, and
     attaches it directly to the startup pack!
2. `autopilot_check(target_path, run_id=None)`:
   - Skips `logs` directory by default (fixes scanning 1,000+ log files).
   - Eliminates self-referential false positives: differentiates code files
     (checks code-comment stubs and unimplemented raises) from Markdown docs
     (only flags explicit unfilled template brackets), and respects inline ignore tags.
3. `autopilot_verify(target_path, test_cmd=None, run_id=None)`:
   - Closed-loop pre-delivery verification combining `autopilot_check()` AND
     real test command execution (`test_cmd`) into one structured PASS/FAIL
     verdict with actionable fix items.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from . import github_skills as gh_mod
from . import quality_audit as audit_mod
from . import learn as learn_mod
from . import dimensions as dim_mod
from . import domain_router as domain_mod
from . import contract as contract_mod
from . import skills as skills_mod
from . import usage_log as usage_mod
from . import state as task_state
from .trace import append_trace

# 2026-12-06 用户定：复杂任务强制加载六条核心技能，必须真跑并记账。
CORE_SIX_SKILLS = (
    "code-master",
    "decision-framework",
    "deep-analysis",
    "flagship-craft",
    "idea-to-ship",
    "ship-code",
)

_BRAKE_PATTERNS = [
    "先聊聊", "先别动手", "别动手", "先别写", "别写代码", "只给思路",
    "只给大纲", "只要大纲", "先讨论", "不要动手", "先不落盘", "只讨论",
]

_CHAT_EXACT = {
    "你好", "hi", "hello", "嗨", "在吗", "早上好", "晚上好", "谢谢", "好的", "ok", "okay",
}

_CODE_HINTS = {
    "代码", "脚本", "python", "react", "html", "css", "js", "ts", "api", "cli",
    "bug", "报错", "修复", "重构", "测试", "pytest", "项目", "工具", "程序",
    "网页", "前端", "后端", "数据库", "动效", "three.js", "webgl", "插件", "升级",
}

_CONTENT_HINTS = {
    "文章", "长文", "文案", "报告", "方案", "讲稿", "总结", "小红书", "公众号",
    "大纲", "润色", "撰写", "写作", "手册", "教程", "指南", "策划", "简报",
}

_SKIP_DIRS = {
    ".venv", "venv", "__pycache__", ".pytest_cache", ".git",
    "node_modules", ".mypy_cache", "logs",
}
_CODE_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".css", ".html", ".sql"}
_DOC_EXTS = {".md", ".txt", ".yaml", ".yml", ".toml", ".json", ".ini"}

# Code-specific red-line patterns (match real comments / stubs, not prose/docs)
_CODE_PATTERNS = [
    ("placeholder_todo", re.compile(r"(?:#|//|/\*)\s*TODO\b", re.IGNORECASE)),
    ("placeholder_fixme", re.compile(r"(?:#|//|/\*)\s*FIXME\b", re.IGNORECASE)),
    ("placeholder_notimplemented", re.compile(r"\braise\s+NotImplementedError\b")),
    ("placeholder_marker", re.compile(r"\[待补充\]|\[INSERT\b|\bPLACEHOLDER_VALUE\b", re.IGNORECASE)),  # autopilot: ignore
]

# Doc-specific red-line patterns (only explicit unfilled template markers)
_DOC_PATTERNS = [
    ("placeholder_marker", re.compile(r"\[待补充\]|\[TODO\]|\[INSERT\s+[^\]]+\]|\[PLACEHOLDER\]", re.IGNORECASE)),  # autopilot: ignore
]

_SECRET_PATTERNS = [
    ("secret_leak_openai_like_key", re.compile(r"sk-[A-Za-z0-9_\-]{16,}")),
    ("secret_leak_private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA )?PRIVATE KEY-----")),
]

_STANDARD_PLAN = [
    "阶段0：建立任务执行合同，深度理解、逐维度检索并落盘 EXECUTION_PROMPT.md",
    "阶段1：宽召回语义精排选技，选中技能真加载并写应用清单；GitHub候选逐维度解剖后采用或淘汰",
    "阶段2：按合同、蓝图、技能规则与成熟方案机制落地完整成品",
    "阶段3：真实测试、客观审计、视觉感知、硬断言与独立评审逐项留证据",
    "阶段4：合同闸门通过后交付，自动复盘并记录技能反馈与记忆进化决定",
]


def classify_route(task: str, mode: str = "auto") -> dict:
    raw = (task or "").strip()
    low = raw.lower()
    for pat in _BRAKE_PATTERNS:
        if pat in low:
            return {
                "route": "discuss_only",
                "track": "none",
                "matched_brake": pat,
                "reason": f"检测到刹车词「{pat}」，只讨论思路/大纲，不落盘干活。",
            }
    if not raw or low in _CHAT_EXACT or (len(raw) <= 6 and not any(h in low for h in _CODE_HINTS | _CONTENT_HINTS)):
        return {
            "route": "chat",
            "track": "none",
            "matched_brake": None,
            "reason": "普通闲聊或极简问候，直接回复，不启动流水线。",
        }

    if mode in ("code", "content", "hybrid"):
        track = mode
    else:
        code_hits = sum(1 for h in _CODE_HINTS if h in low)
        content_hits = sum(1 for h in _CONTENT_HINTS if h in low)
        if code_hits > 0 and content_hits > 0:
            track = "hybrid"
        elif code_hits > 0:
            track = "code"
        elif content_hits > 0:
            track = "content"
        else:
            track = "hybrid"

    return {
        "route": "ship",
        "track": track,
        "matched_brake": None,
        "reason": f"触发 idea-to-ship 默认直出成品（赛道：{track}）。",
    }


def autopilot_start(
    task: str,
    *,
    mode: str = "auto",
    limit: int = 5,
    max_pick: int = 3,
    min_score: float = 8.0,
    layer: str = "all",
    auto_github: bool | None = None,
    github_disabled_by_user: bool = False,
    min_stars: int = 50,
    project_dir: str | None = None,
    target_path: str | None = None,
    direction: str | None = None,
    project_scope: str | None = None,
) -> dict:
    """Start a complex task and create its persistent execution contract.

    Candidates are not completion.  Local skills must be semantically selected
    through ``contract select-skills`` before their full text counts as loaded,
    and every GitHub dimension must later be adopted or rejected with evidence.
    """
    decision = classify_route(task, mode=mode)
    if decision["route"] != "ship":
        return {
            "route_decision": decision,
            "run_id": None,
            "plan_steps": [],
            "delivery_skills": [],
            "core_skills_loaded": [],
            "skill_candidates": [],
            "picked_skills": [],
            "github_auto_installed": [],
            "learn_context": None,
            "contract": None,
            "next_step": "直接与用户沟通回复，不落盘、不创建 run。",
        }

    run_id = uuid.uuid4().hex[:12]
    state = task_state.TaskState(run_id=run_id, task=task[:500], goal=task[:500], contract_required=True)
    if project_scope:
        state.project_scope = project_scope
    elif project_dir:
        state.project_scope = task_state._derive_scope_from_dir(project_dir)
    task_state.save_state(state)
    append_trace(
        run_id=run_id,
        step=0,
        event="run_started",
        args={"task": task[:500], "via": "autopilot", "auto_github": auto_github,
              "project_dir": project_dir, "target_path": target_path},
        status="active",
    )
    state = task_state.apply_plan(state, list(_STANDARD_PLAN), goal=task[:500])
    append_trace(
        run_id=run_id,
        step=state.steps,
        event="plan_updated",
        args={"steps": len(state.plan_steps), "via": "autopilot"},
        status=state.status,
    )
    if direction:
        state, _lock_file = task_state.lock_direction(
            state, direction, project_scope=state.project_scope, project_dir=project_dir
        )

    domain_profile = domain_mod.classify_domain(task, project_dir=project_dir)
    usage_mod.log_feature("domain_classify", run_id=run_id,
                          domain=domain_profile.get("primary_domain"),
                          ambiguous=bool(domain_profile.get("ambiguous")))
    learn_ctx = learn_mod.build_learn_context(
        query=task, run_id=run_id, limit=limit,
        scope=state.project_scope if state.project_scope != "global" else None,
    )
    usage_mod.log_feature("learn_context", run_id=run_id,
                          items=len(learn_ctx.get("items") or []))
    checklist = dim_mod.dimension_checklist(domain_profile.get("primary_domain"))
    _seen_dims = {item["dimension"] for item in checklist}
    for _secondary in domain_profile.get("secondary_domains") or []:
        for item in dim_mod.dimension_checklist(_secondary):
            if item["dimension"] not in _seen_dims:
                checklist.append(item)
                _seen_dims.add(item["dimension"])

    core_skills_loaded = []
    for _core_name in CORE_SIX_SKILLS:
        _loaded = skills_mod.load_skill(_core_name, run_id=run_id)
        core_skills_loaded.append({
            "name": _loaded["name"],
            "trigger": _loaded["trigger"],
            "path": _loaded["path"],
            "content": _loaded["content"],
            "content_hash": _loaded["content_hash"],
            "chars": _loaded["chars"],
            "summary_only": _loaded["summary_only"],
        })
    usage_mod.log_feature("core_six_skills", run_id=run_id, skills=list(CORE_SIX_SKILLS))
    append_trace(
        run_id=run_id,
        step=state.steps,
        event="core_skills_loaded",
        args={"skills": list(CORE_SIX_SKILLS)},
        status=state.status,
    )

    track = decision["track"]
    delivery_skills = ["idea-to-ship", "flagship-craft"]
    if track in ("code", "hybrid"):
        delivery_skills.append("ship-code")
    if track in ("content", "hybrid"):
        delivery_skills.append("ship-content")
    delivery_skills_loaded = []
    if "ship-content" in delivery_skills:
        loaded_content = skills_mod.load_skill("ship-content", run_id=run_id)
        delivery_skills_loaded.append({
            "name": loaded_content["name"],
            "trigger": loaded_content["trigger"],
            "path": loaded_content["path"],
            "content": loaded_content["content"],
            "content_hash": loaded_content["content_hash"],
            "chars": loaded_content["chars"],
            "summary_only": loaded_content["summary_only"],
        })

    # Two-stage local selection: hybrid recall returns candidates only.
    recall_queries = [task]
    recommended_query = str(domain_profile.get("recommended_skill_query") or "").strip()
    if recommended_query and recommended_query != task:
        recall_queries.append(recommended_query)
    try:
        recall_res = skills_mod.recall_skills(
            recall_queries,
            top=25,
            layer=layer,
            domain=domain_profile.get("primary_domain"),
            hybrid=True,
        )
        skill_candidates = list(recall_res.get("candidates") or [])
        skill_recommendation = recall_res.get("rerank_instruction") or ""
    except Exception as exc:
        pick_res = skills_mod.pick_skills(task, max_pick=25, top=25, min_score=min_score, layer=layer)
        skill_candidates = [
            {
                "name": c["name"], "layer": c["layer"], "category": c.get("category", ""),
                "usage_zh": c.get("usage", ""), "usage_en": "", "keywords": "",
                "path": c.get("path", ""), "recall_score": c.get("final_score", 0),
                "matched_queries": c.get("matched_angles", []),
            }
            for c in pick_res.get("candidates", [])
        ]
        skill_recommendation = f"hybrid recall failed ({exc}); keyword candidates require semantic selection"
    usage_mod.log_feature("skill_recall", run_id=run_id, candidates=len(skill_candidates),
                          domain=domain_profile.get("primary_domain"))
    # Backward-compatible field, explicitly not selected or loaded.
    picked = [
        {
            "name": c["name"],
            "layer": c.get("layer"),
            "path": c.get("path"),
            "final_score": c.get("recall_score"),
            "confidence_tier": "candidate",
            "status": "candidate_not_selected",
            "reason": c.get("usage_zh") or c.get("usage_en") or "",
            "load_cmd": f"python3 -m app.cli contract select-skills {run_id} '<json>'",
        }
        for c in skill_candidates[:max_pick]
    ]

    github_installed: list[dict] = []
    github_candidates: list[dict] = []
    do_github = auto_github if auto_github is not None else not os.environ.get("PYTEST_CURRENT_TEST")
    if do_github:
        from concurrent.futures import ThreadPoolExecutor

        def _search_dimension(item: dict) -> dict:
            result = skills_mod.search_github_dimension(
                item["dimension"], item["github_query"],
                run_id=run_id, limit=3, min_stars=min_stars,
            )
            return {**item, **result}

        with ThreadPoolExecutor(max_workers=min(3, len(checklist) or 1)) as pool:
            checklist = list(pool.map(_search_dimension, checklist))
        for item in checklist:
            for candidate in item.get("candidates") or []:
                github_candidates.append({**candidate, "dimension_id": item["id"]})
        discovered = sum(1 for item in checklist if item.get("status") == "discovered")
        github_note = (
            f"生态CLI已逐维度检索 {discovered}/{len(checklist)} 个维度，候选 {len(github_candidates)} 个；"
            "候选仍须用连接器复核并逐维度记录采用或淘汰，未自动安装。"
        )
    else:
        for item in checklist:
            item["status"] = "not_applicable" if github_disabled_by_user else "pending"
            item["candidates"] = []
            item["error"] = "explicitly disabled"
        github_note = "GitHub 检索被显式关闭，合同维度记为 user_disabled_github。"

    memory_items = list(learn_ctx.get("items") or [])
    contract = contract_mod.create_contract(
        run_id=run_id,
        task=task,
        track=track,
        domain_profile=domain_profile,
        dimensions=checklist,
        skill_candidates=skill_candidates,
        core_skills=core_skills_loaded,
        delivery_skills_loaded=delivery_skills_loaded,
        memory_items=memory_items,
        project_dir=project_dir,
        target_path=target_path,
        direction=direction,
        project_scope=state.project_scope,
        github_enabled=bool(do_github),
        github_disabled_by_user=github_disabled_by_user,
    )
    gate = contract_mod.gate_status(contract)

    return {
        "route_decision": decision,
        "run_id": run_id,
        "plan_steps": state.plan_steps,
        "delivery_skills": delivery_skills,
        "delivery_skills_loaded": delivery_skills_loaded,
        "core_skills_loaded": core_skills_loaded,
        "domain_profile": domain_profile,
        "dimension_checklist": checklist,
        "github_candidates": github_candidates,
        "contract": {
            "path": str(contract_mod.contract_path(run_id)),
            "status": contract["status"],
            "gate": gate,
        },
        "execution_checklist": contract_mod.execution_checklist(contract),
        "skill_candidates": skill_candidates,
        "picked_skills": picked,
        "github_auto_installed": github_installed,
        "github_note": github_note,
        "skill_angles_used": recall_queries,
        "skill_recommendation": skill_recommendation,
        "learn_context": {
            "facts": learn_ctx["facts"],
            "lessons": learn_ctx["lessons"],
            "semantic_memories": learn_ctx["semantic_memories"],
            "items": memory_items,
            "context_text": learn_ctx["context_text"],
        },
        "delivery_template": [
            "成品路径",
            "一键运行/查看方法",
            "合同闸门结果与证据位置",
            "实际加载并应用的技能及反馈",
            "逐维度GitHub采用或淘汰记录",
            f"run_id: {run_id}",
        ],
    }


def _record_contract(run_id: str | None, requirement_id: str, to_status: str, payload: dict) -> dict | None:
    if not run_id or not contract_mod.contract_exists(run_id):
        return None
    try:
        contract = contract_mod.load_contract(run_id)
        req = next((r for r in contract["requirements"] if r["id"] == requirement_id), None)
        if req is None or req["status"] in {"feedback", "rejected"}:
            return None
        if req["status"] == "not_applicable" and to_status == "verified":
            contract_mod.activate_requirement(run_id, requirement_id, {
                "type": "condition_occurred", "reason": "tool evidence recorded",
            })
            req = next(r for r in contract_mod.load_contract(run_id)["requirements"] if r["id"] == requirement_id)
        # Acceptance tools can be rerun after a failure; reset failed state first.
        if req["status"] == "failed" and to_status == "verified":
            contract_mod.advance_requirement(
                run_id, requirement_id, "pending",
                {"type": "retry", "reason": "rerunning acceptance after failure"}, actor="ecosystem",
            )
            req = next(r for r in contract_mod.load_contract(run_id)["requirements"] if r["id"] == requirement_id)
        # Most acceptance requirements start pending; walk the state machine
        # without skipping, using the same evidence payload at each step.
        order = ["pending", "discovered", "selected", "loaded", "applied", "verified", "feedback"]
        if req["status"] == to_status == "verified":
            return contract_mod.advance_requirement(
                run_id, requirement_id, "verified", {**payload, "stage": "verified_refresh"}, actor="ecosystem"
            )
        result = None
        while req["status"] != to_status:
            nxt = order[order.index(req["status"]) + 1]
            result = contract_mod.advance_requirement(
                run_id, requirement_id, nxt, {**payload, "stage": nxt}, actor="ecosystem"
            )
            req = result["requirement"]
        return result
    except Exception as exc:
        return {"contract_error": str(exc)}

def autopilot_check(target_path: str, run_id: str | None = None) -> dict:
    """Deterministic pre-delivery quality_bar scanner (zero self-referential noise)."""
    p = Path(target_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"target not found: {p}")

    files: list[Path] = []
    if p.is_file():
        files = [p]
    else:
        for item in sorted(p.rglob("*")):
            if any(part in _SKIP_DIRS for part in item.parts):
                continue
            if item.is_file():
                files.append(item)

    blocking: list[dict] = []
    warnings: list[dict] = []
    has_code = False
    has_readme = False
    has_tests = False
    scanned = 0

    for f in files:
        rel = str(f.relative_to(p)) if p.is_dir() else f.name
        ext = f.suffix.lower()
        if f.name.lower() == "readme.md":
            has_readme = True
        if ext in (".py", ".js", ".ts", ".tsx", ".jsx"):
            has_code = True
            if "test" in f.name.lower() or "tests" in f.parts:
                has_tests = True
        if f.stat().st_size == 0 and f.name != "__init__.py" and not f.name.endswith((".db-wal", ".db-shm")):
            blocking.append({"file": rel, "issue": "empty_file", "detail": "文件为空 (0 字节)"})
            continue
        if ext not in _CODE_EXTS and ext not in _DOC_EXTS:
            continue
        scanned += 1
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        patterns = _CODE_PATTERNS if ext in _CODE_EXTS else _DOC_PATTERNS
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "autopilot: ignore" in line:
                continue
            for issue_code, pat in patterns:
                if pat.search(line):
                    blocking.append({
                        "file": rel,
                        "line": lineno,
                        "issue": issue_code,
                        "detail": line.strip()[:120],
                    })
            for issue_code, pat in _SECRET_PATTERNS:
                if pat.search(line):
                    blocking.append({
                        "file": rel,
                        "line": lineno,
                        "issue": issue_code,
                        "detail": "[REDACTED SECRET PATTERN]",
                    })

    if p.is_dir() and has_code:
        if not has_readme:
            warnings.append({"file": str(p.name), "issue": "missing_readme", "detail": "代码项目缺少极简 README.md"})
        if not has_tests:
            warnings.append({"file": str(p.name), "issue": "missing_tests", "detail": "未发现自动化测试文件 (test_*.py)"})

    passed = len(blocking) == 0
    result = {
        "target": str(p),
        "pass": passed,
        "files_scanned": scanned,
        "blocking_count": len(blocking),
        "warning_count": len(warnings),
        "blocking_issues": blocking[:50],
        "warnings": warnings,
        "summary": (
            f"质检通过：扫描 {scanned} 个文本文件，0 项阻塞性问题，{len(warnings)} 项提示。"
            if passed
            else f"质检未通过：扫描 {scanned} 个文本文件，发现 {len(blocking)} 项阻塞性问题（需修复后再交付）。"
        ),
    }

    if run_id:
        append_trace(
            run_id=run_id,
            step=0,
            event="autopilot_checked",
            tool_name="autopilot_check",
            args={"target": str(p)[:300], "pass": passed, "blocking": len(blocking)},
            status="active",
        )
    return result


def autopilot_verify(
    target_path: str,
    *,
    test_cmd: str | None = None,
    run_id: str | None = None,
    timeout_sec: int = 120,
) -> dict:
    """Closed-loop pre-delivery verification: static check + real test run."""
    static_res = autopilot_check(target_path, run_id=run_id)
    test_res: dict | None = None
    tests_ok = True

    if test_cmd and test_cmd.strip():
        cwd = Path(target_path).expanduser().resolve()
        if cwd.is_file():
            cwd = cwd.parent
        proc = subprocess.run(
            test_cmd,
            shell=True,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        tests_ok = proc.returncode == 0
        test_res = {
            "command": test_cmd,
            "cwd": str(cwd),
            "exit_code": proc.returncode,
            "passed": tests_ok,
            "stdout_tail": (proc.stdout or "")[-2000:],
            "stderr_tail": (proc.stderr or "")[-1000:],
        }

    contract_required = bool(run_id and contract_mod.contract_exists(run_id))
    if contract_required and not (test_cmd and test_cmd.strip()):
        tests_ok = False
        test_res = {
            "command": None,
            "passed": False,
            "error": "contract task requires a real test command",
        }
    overall_pass = bool(static_res["pass"]) and tests_ok
    contract_result = None
    if run_id and contract_required:
        if overall_pass:
            contract_result = _record_contract(run_id, "acceptance_verify", "verified", {
                "type": "autopilot_verify",
                "pass": True,
                "target": str(Path(target_path).expanduser().resolve()),
                "test_command": test_cmd,
                "exit_code": test_res.get("exit_code") if test_res else None,
                "static_blocking_count": static_res.get("blocking_count"),
                "target_digest": contract_mod._target_digest(str(Path(target_path).expanduser().resolve())),
            })
        else:
            contract_result = _record_contract(run_id, "acceptance_verify", "failed", {
                "type": "autopilot_verify",
                "error": "autopilot verify failed or no real test command was supplied",
                "target": str(Path(target_path).expanduser().resolve()),
                "test_command": test_cmd,
            })
    return {
        "pass": overall_pass,
        "static_check": static_res,
        "test_run": test_res,
        "summary": (
            "全自动验收通过（静态红线清零 + 实测命令通过）。"
            if overall_pass
            else "全自动验收未通过，请根据 blocking_issues 或 test_run 报错自动修复后重试（最多 3 轮）。"
        ),
        "contract": contract_result,
    }


def save_blueprint(
    run_id: str,
    payload: dict,
    *,
    output_dir: str | None = None,
) -> dict:
    """Persist Muse's deepened intent, self-generated constraint prompt,
    skill checklist, GitHub mature-solution takeaways, and 100-point rubric
    as `EXECUTION_PROMPT.md` + `blueprint_<run_id>.json` (v4).
    """
    state = task_state.load_task_state(run_id)
    if not isinstance(payload, dict):
        raise ValueError("blueprint payload must be a JSON object")

    deep_intent = str(payload.get("deep_intent") or "").strip()
    self_prompt = str(payload.get("self_prompt") or "").strip()
    if not deep_intent or not self_prompt:
        raise ValueError("blueprint requires non-empty 'deep_intent' and 'self_prompt'")

    strict = bool(payload.get("flagship_strict", False))
    product_vision = str(payload.get("product_vision") or "").strip()
    tech_stack = str(payload.get("tech_stack_and_architecture") or "").strip()
    github_deep_refs = list(payload.get("github_deep_refs") or [])
    aesthetic_direction = str(payload.get("aesthetic_direction") or "").strip()
    interaction_choreography = str(payload.get("interaction_choreography") or "").strip()
    anti_slop_rules = list(payload.get("anti_slop_rules") or [])

    if strict:
        missing_flagship = []
        if len(product_vision) < 30:
            missing_flagship.append("product_vision (>=30字，旗舰定位与标志性记忆点)")
        if len(aesthetic_direction) < 30:
            missing_flagship.append("aesthetic_direction (>=30字，字体/色彩Token/空间呼吸与禁用的AI俗套)")
        if len(interaction_choreography) < 30:
            missing_flagship.append("interaction_choreography (>=30字，快捷键/微动效/抽屉收纳/撤销机制)")
        if len(anti_slop_rules) < 3:
            missing_flagship.append("anti_slop_rules (至少3条针对本单的反AI味硬禁令)")
        if len(self_prompt) < 120:
            missing_flagship.append("self_prompt (>=120字，拒绝敷衍简短提示词)")
        if missing_flagship:
            raise ValueError(
                "flagship blueprint rejected (too shallow/generic): missing "
                + "; ".join(missing_flagship)
            )

    bottlenecks = list(payload.get("quality_bottlenecks") or [])
    skill_queries = list(payload.get("skill_queries") or [])
    github_queries = list(payload.get("github_queries") or [])
    skill_rules = list(payload.get("skill_rules") or [])
    github_refs = list(payload.get("github_references") or [])
    rubric = list(payload.get("rubric") or [])
    pass_score = int(payload.get("pass_score") or 85)

    lines = [
        f"# EXECUTION_PROMPT — run {run_id}",
        "",
        "## 1. 深度理解与隐藏需求",
        deep_intent,
        "",
    ]
    if tech_stack:
        lines += ["## 1.4 前沿技术架构与工程栈", tech_stack, ""]
    if github_deep_refs:
        lines += ["## 1.45 深度参考的 GitHub 高星项目清单"] + [f"- {g}" for g in github_deep_refs] + [""]
    if product_vision:
        lines += ["## 1.5 旗舰产品愿景与标志性记忆点 (Signature Moment)", product_vision, ""]
    if aesthetic_direction:
        lines += ["## 1.6 前沿美学与排印体系", aesthetic_direction, ""]
    if interaction_choreography:
        lines += ["## 1.7 旗舰交互编排（快捷键/收纳/动效/容错）", interaction_choreography, ""]
    if anti_slop_rules:
        lines += ["## 1.8 反 AI 味硬禁令"] + [f"- {r}" for r in anti_slop_rules] + [""]
    if bottlenecks:
        lines += ["## 2. 本次最关键的质量瓶颈（必须攻克）"] + [f"- {b}" for b in bottlenecks] + [""]
    lines += [
        "## 3. 自生成专家级自我约束提示词",
        self_prompt,
        "",
    ]
    if skill_queries or github_queries:
        lines.append("## 4. 精准检索策略（由 Muse 深度理解生成）")
        if skill_queries:
            lines.append(f"- 本地宽召回角度：`{' | '.join(str(q) for q in skill_queries)}`")
        if github_queries:
            lines.append(f"- GitHub 成熟方案/高星技能英文检索词：`{' | '.join(str(q) for q in github_queries)}`")
        lines.append("")
    if skill_rules:
        lines += ["## 5. 已加载技能的硬性执行清单（交付前逐条打勾）"] + [f"- [ ] {r}" for r in skill_rules] + [""]
    if github_refs:
        lines += ["## 6. GitHub 成熟方案吸收要点"] + [f"- {g}" for g in github_refs] + [""]
    if rubric:
        lines += [f"## 7. 100 分质量验收标准（低于 {pass_score} 分必须自动返工精修）"] + [f"- {item}" for item in rubric] + [""]

    md_text = "\n".join(lines).strip() + "\n"
    target_base = Path(output_dir).expanduser().resolve() if output_dir else task_state.logs_dir()
    target_base.mkdir(parents=True, exist_ok=True)
    md_path = target_base / (f"EXECUTION_PROMPT_{run_id}.md" if not output_dir else "EXECUTION_PROMPT.md")
    md_path.write_text(md_text, encoding="utf-8")

    bp_json_path = task_state.logs_dir() / f"blueprint_{run_id}.json"
    task_state.logs_dir().mkdir(parents=True, exist_ok=True)
    bp_record = {
        "run_id": run_id,
        "pass_score": pass_score,
        "markdown_path": str(md_path),
        **payload,
    }
    bp_json_path.write_text(json.dumps(bp_record, ensure_ascii=False, indent=2), encoding="utf-8")

    # Record blueprint as step 0 artifact if plan exists
    if state.plan_steps:
        task_state.apply_checkpoint(state, 0, note="已生成深度约束提示词 EXECUTION_PROMPT.md", artifact=str(md_path))
    append_trace(
        run_id=run_id,
        step=state.steps,
        event="blueprint_saved",
        tool_name="autopilot_blueprint",
        args={"md_path": str(md_path)[:300], "pass_score": pass_score},
        status=state.status,
    )
    contract_result = None
    if contract_mod.contract_exists(run_id) and skill_rules:
        contract_result = _record_contract(run_id, "blueprint", "verified", {
            "type": "blueprint",
            "path": str(md_path),
            "json_path": str(bp_json_path),
            "skill_rules": skill_rules,
            "github_references": github_refs or github_deep_refs,
            "hard_checks": rubric,
        })
    return {
        "run_id": run_id,
        "markdown_path": str(md_path),
        "json_path": str(bp_json_path),
        "pass_score": pass_score,
        "skill_queries": skill_queries,
        "github_queries": github_queries,
        "contract": contract_result,
        "contract_recorded": bool(contract_result and not contract_result.get("contract_error")),
    }


def autopilot_audit(
    target_path: str,
    *,
    kind: str = "auto",
    visual_verified: bool = False,
    pass_score: int = 85,
    run_id: str | None = None,
) -> dict:
    """Deterministic anti-slop & craft audit (replaces fake self-grading)."""
    res = audit_mod.audit_deliverable(
        target_path,
        kind=kind,
        visual_verified=visual_verified,
        pass_score=pass_score,
    )
    if run_id:
        append_trace(
            run_id=run_id,
            step=0,
            event="autopilot_audited",
            tool_name="autopilot_audit",
            args={
                "target": str(target_path)[:300],
                "score": res["deterministic_score"],
                "pass": res["pass"],
                "blocking": res["blocking_count"],
            },
            status="active",
        )
        if res.get("pass"):
            res["contract"] = _record_contract(run_id, "acceptance_audit", "verified", {
                "type": "autopilot_audit",
                "pass": True,
                "target": str(Path(target_path).expanduser().resolve()),
                "blocking_count": res.get("blocking_count"),
                "deterministic_score": res.get("deterministic_score"),
                "target_digest": contract_mod._target_digest(str(Path(target_path).expanduser().resolve())),
            })
        else:
            res["contract"] = _record_contract(run_id, "acceptance_audit", "failed", {
                "type": "autopilot_audit",
                "error": "autopilot audit has blocking issues",
                "target": str(Path(target_path).expanduser().resolve()),
                "blocking_count": res.get("blocking_count"),
            })
    return res


def build_adversarial_review(
    target_path: str,
    *,
    run_id: str | None = None,
) -> dict:
    """Generate a standardized 4-axis adversarial review packet (v9, inspired by codex-plugin-cc)."""
    from . import logs_mgmt, repomap

    p = Path(target_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"target not found: {p}")

    chk = autopilot_check(str(p), run_id=run_id)
    rm = repomap.build_repomap(str(p), max_files=40, max_chars=4000) if p.is_dir() else None

    git_diff_stat = ""
    if p.is_dir():
        try:
            proc = subprocess.run(
                ["git", "diff", "--stat"],
                cwd=str(p),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                git_diff_stat = proc.stdout.strip()[:2000]
        except OSError:
            pass

    axes = [
        {
            "axis": "1. 架构取舍与替代方案",
            "prompt": "核心模块边界是否过度复杂或耦合过紧？是否存在更简洁、维护成本更低的方案？",
        },
        {
            "axis": "2. 边界条件与并发竞态",
            "prompt": "空输入、超大文件、网络断连、并发写盘、路径冲突或编码异常时会不会静默损坏状态？",
        },
        {
            "axis": "3. 数据丢失与回滚安全",
            "prompt": "覆写/合并/清理动作是否有备份或可撤回机制？失败一半时是否会留下脏状态？",
        },
        {
            "axis": "4. 诚实未验证项与证据缺口",
            "prompt": "哪些结论是真实运行测出来的，哪些只是推断或 Mock？列出至少 3 个真实短板再放行。",
        },
    ]

    hot_files = [e["path"] for e in (rm["entries"][:8] if rm else [])]
    lines = [
        f"# Adversarial Review Brief — {p.name}",
        "",
        f"- 静态自检：{chk['summary']}",
        f"- 高中心度核心文件（PageRank Top）：{', '.join(hot_files) if hot_files else '(单文件/无代码文件)'}",
    ]
    if git_diff_stat:
        lines += ["", "## 当前未提交变更（git diff --stat）", "```", git_diff_stat, "```"]
    lines += ["", "## 四维对抗式挑刺清单（交由全新上下文独立评审官逐条质询）"]
    for a in axes:
        lines.append(f"- **{a['axis']}**：{a['prompt']}")

    rev_dir = logs_mgmt.get_logs_dir() / "reviews" / (run_id or "adhoc")
    rev_dir.mkdir(parents=True, exist_ok=True)
    brief_path = rev_dir / "ADVERSARIAL_REVIEW.md"
    brief_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {
        "target": str(p),
        "brief_path": str(brief_path),
        "execution_status": "brief_generated_not_reviewed",
        "static_pass": chk["pass"],
        "blocking_count": chk["blocking_count"],
        "hot_files": hot_files,
        "has_git_diff": bool(git_diff_stat),
        "axes": axes,
    }
