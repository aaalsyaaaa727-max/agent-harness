"""Bio-Inspired Hippocampal Reflection & Auto-Skill Synthesis (v7).

After a run finishes, reads `traces.jsonl`, `state_<run_id>.json`, and
`blueprint_<run_id>.json` to produce a structured post-mortem reflection
(failures, tool patterns, latency, candidate lessons) and optionally
synthesizes a reusable `SKILL.md` directly into `custom-skills/` so every
major completed project permanently upgrades Muse's capabilities.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import logs_mgmt
from . import memory as memory_mod
from . import skills as skills_mod

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def reflect_run(run_id: str) -> dict:
    """Analyze a run's execution trace and summarize failures & reusable patterns."""
    logs_dir = logs_mgmt.get_logs_dir()
    state_file = logs_dir / f"state_{run_id}.json"
    bp_file = logs_dir / f"blueprint_{run_id}.json"
    trace_file = logs_dir / "traces.jsonl"

    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else None
    blueprint = json.loads(bp_file.read_text(encoding="utf-8")) if bp_file.is_file() else None

    traces: list[dict] = []
    if trace_file.is_file():
        for line in trace_file.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("run_id") == run_id:
                traces.append(rec)

    tool_counts: dict[str, int] = {}
    failures: list[dict] = []
    total_latency_ms = 0.0
    for rec in traces:
        tname = rec.get("tool_name")
        if tname:
            tool_counts[tname] = tool_counts.get(tname, 0) + 1
        if rec.get("latency_ms"):
            total_latency_ms += float(rec["latency_ms"])
        if rec.get("event") == "tool_failed":
            failures.append({
                "step": rec.get("step"),
                "stop_reason": rec.get("stop_reason"),
                "args": rec.get("args"),
            })

    contract_failures = []
    try:
        from . import contract as contract_mod
        if contract_mod.contract_exists(run_id):
            contract = contract_mod.load_contract(run_id)
            contract_failures = [r["id"] for r in contract["requirements"] if r["status"] == "failed"]
            if contract_failures:
                failures.append({"step": None, "stop_reason": "contract_failed", "args": {"requirements": contract_failures}})
    except Exception:
        pass
    suggestions: list[str] = []
    if failures:
        suggestions.append(f"本次运行出现 {len(failures)} 次工具失败，建议将根因与避坑规则记入 `memory lesson add`。")
    if blueprint and blueprint.get("tech_stack_and_architecture"):
        suggestions.append("本次沉淀了完整前沿架构蓝图，可通过 `reflect synthesize-skill` 自动合成为私有可复用技能。")
    if not suggestions:
        suggestions.append("本次运行无异常失败，已记录工具调用统计。")

    report = {
        "run_id": run_id,
        "task": state.get("task") if isinstance(state, dict) else None,
        "status": state.get("status") if isinstance(state, dict) else "unknown",
        "trace_events": len(traces),
        "total_latency_ms": round(total_latency_ms, 2),
        "tool_counts": tool_counts,
        "failure_count": len(failures),
        "failures": failures[:10],
        "has_blueprint": blueprint is not None,
        "suggestions": suggestions,
        "lessons_recorded": 0,
        "lesson_error": None,
        "playbook_saved": False,
        "playbook_error": None,
        "consolidate_preview": None,
    }
    # Reflection is not complete as a suggestion list: persist the report,
    # record a lesson when failures occurred, and append a reusable playbook.
    logs_dir.mkdir(parents=True, exist_ok=True)
    report_path = logs_dir / f"reflection_{run_id}.json"
    if failures:
        try:
            memory_mod.lesson_add(
                domain=(state.get("project_scope") if isinstance(state, dict) else None) or "reflect",
                mistake=f"Run {run_id} recorded {len(failures)} tool failure(s).",
                rule="Inspect the reflection report and fix the recorded failure cause before repeating the same step.",
                source_run_id=run_id,
            )
            report["lessons_recorded"] = 1
        except Exception as exc:
            report["lesson_error"] = str(exc)
    try:
        playbook_path = logs_dir / "playbooks.jsonl"
        with playbook_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now(timezone.utc).isoformat(),
                "run_id": run_id,
                "task": report["task"],
                "tool_counts": tool_counts,
                "failure_count": len(failures),
                "has_blueprint": blueprint is not None,
            }, ensure_ascii=False) + "\n")
        report["playbook_saved"] = True
    except Exception as exc:
        report["playbook_error"] = str(exc)
    try:
        preview = memory_mod.consolidate_memories(dry_run=True)
        report["consolidate_preview"] = {
            key: preview.get(key) for key in (
                "expired_removed", "merged", "duplicates_removed", "remaining"
            ) if key in preview
        } or {"checked": True}
    except Exception as exc:
        report["consolidate_preview"] = {"error": str(exc)}
    report["report_path"] = str(report_path)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def synthesize_skill(
    skill_name: str,
    *,
    trigger: str,
    run_id: str,
    rules: list[str] | None = None,
    custom_dir: Path | None = None,
) -> dict:
    """Distill a completed run's blueprint & lessons into a reusable Layer B SKILL.md."""
    slug = (skill_name or "").strip().lower()
    if not _SLUG_RE.match(slug) or len(slug) > 64:
        raise ValueError(f"invalid skill name (lowercase alphanumeric + hyphen only): {skill_name!r}")
    if not trigger or not trigger.strip():
        raise ValueError("trigger must not be empty")

    logs_dir = logs_mgmt.get_logs_dir()
    bp_file = logs_dir / f"blueprint_{run_id}.json"
    bp = json.loads(bp_file.read_text(encoding="utf-8")) if bp_file.is_file() else {}

    lines = [
        "---",
        f"name: {slug}",
        f'description: "{trigger.strip()}"',
        f"synthesized_from_run: {run_id}",
        f"created_at: {datetime.now(timezone.utc).isoformat()}",
        "---",
        "",
        f"# {slug}",
        "",
        f"Trigger: {trigger.strip()}",
        "",
    ]
    if bp.get("tech_stack_and_architecture"):
        lines += ["## 推荐技术架构", "", str(bp["tech_stack_and_architecture"]), ""]
    if bp.get("github_deep_refs"):
        lines += ["## 已验证高星参考项目", ""] + [f"- {g}" for g in bp["github_deep_refs"]] + [""]
    combined_rules = list(rules or []) + list(bp.get("anti_slop_rules") or []) + list(bp.get("skill_rules") or [])
    if combined_rules:
        lines += ["## 核心执行铁律", ""] + [f"- {r}" for r in dict.fromkeys(combined_rules)] + [""]
    if bp.get("self_prompt"):
        lines += ["## 专家级执行总纲", "", str(bp["self_prompt"]), ""]

    content = "\n".join(lines).strip() + "\n"
    _, local_dir, _, _ = skills_mod._resolve_paths(None, custom_dir, None, None)
    dest_dir = Path(local_dir) / slug
    dest_file = dest_dir / "SKILL.md"
    dest_dir.mkdir(parents=True, exist_ok=True)
    if dest_file.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        dest_file.replace(dest_dir / f"SKILL.md.bak-{stamp}")
    tmp = dest_dir / ".SKILL.md.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, dest_file)

    try:
        skills_mod.reindex_local_skills(custom_dir=local_dir)
    except Exception:
        pass
    try:
        memory_mod.record_skill_event(slug, "promote", note=f"synthesized:{run_id}")
    except Exception:
        pass

    return {
        "name": slug,
        "path": f"custom-skills/{slug}/SKILL.md",
        "source_run_id": run_id,
        "chars": len(content),
    }
