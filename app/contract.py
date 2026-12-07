"""Task execution contract: state machine + evidence gate (v10.7).

A complex task no longer completes because a search returned candidates, a
brief was generated, or a checklist was printed.  Every mandatory feature is
a requirement with an explicit status and evidence.  The delivery gate only
accepts the required terminal status (or an objective not-applicable /
rejected decision where that is meaningful).

The contract is the single writer for requirement state.  Events form a
SHA-256 hash chain so later edits to the JSON are detectable at gate time.
This module cannot prove a model's internal reasoning; it proves that the
recorded chain contains the required witnesses.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from contextlib import contextmanager
from typing import Any

from . import state as task_state
from . import usage_log as usage_mod

STATUS_ORDER = {
    "pending": 0,
    "discovered": 1,
    "selected": 2,
    "loaded": 3,
    "applied": 4,
    "verified": 5,
    "feedback": 6,
}
TERMINAL_SIDE = {"rejected", "not_applicable"}
ALL_STATUSES = set(STATUS_ORDER) | TERMINAL_SIDE | {"failed"}

# Objective not-applicable reasons.  Free-text "not applicable" is rejected.
NA_REASONS = {
    "no_memory_items",
    "user_disabled_github",
    "no_existing_target",
    "no_existing_codebase",
    "single_agent_scope",
    "no_visual_target",
    "no_code_or_media_target",
    "no_large_output_recorded",
    "pipeline_not_used",
    "no_external_reference_needed",
}

# Only objectively conditional requirements may be manually marked NA, and
# only with the matching reason.  Core skills, review, acceptance, blueprint,
# direction, domain, memory, skill selection and GitHub dimensions cannot be
# talked out of the gate.
NA_ALLOWED = {
    "safety_net": {"no_existing_target"},
    "repomap": {"no_existing_codebase"},
    "orchestration": {"single_agent_scope"},
    "acceptance_see": {"no_visual_target"},
    "verifier_checkpoint": {"no_code_or_media_target"},
    "context_guard": {"no_large_output_recorded"},
    "pipeline_stages": {"pipeline_not_used"},
}

# These requirements may only be completed by the tool that produced the
# evidence, not by a hand-written contract advance payload.
TOOL_ONLY_KINDS = {
    "acceptance_verify", "acceptance_audit", "verifier_checkpoint",
    "repomap", "safety_net", "blueprint", "direction_lock",
    "context_guard", "pipeline_stages", "orchestration", "reflect_evolution",
}

NEXT_ACTIONS = {
    "core_skills": "record one applied rule and evidence reference for every loaded core/delivery skill",
    "domain_routing": "confirm the domain and record the routing decisions actually used",
    "memory_recall": "record applied/rejected decisions for every recalled memory item",
    "skill_selection": "semantically select 0-3 skills with contract select-skills",
    "skill": "apply the loaded skill, verify its evidence, then record feedback",
    "github_dimension": "search this dimension and record adopted/rejected/no-fit with inspect evidence",
    "blueprint": "save a blueprint with skill rules and hard acceptance checks",
    "direction_lock": "lock direction and project scope",
    "safety_net": "record backup, shadow snapshot, or patch evidence before delivery",
    "repomap": "build a repository map for the existing codebase",
    "orchestration": "record actual agent IDs, artifacts, and join verification for every node",
    "independent_review": "record an independent reviewer report, at least three findings, fixes, and re-verification",
    "acceptance_verify": "run autopilot verify with a real test command",
    "acceptance_audit": "run autopilot audit and fix blocking issues",
    "acceptance_see": "capture and inspect desktop/mobile screenshots",
    "verifier_checkpoint": "run verifier checkpoint and resolve FAIL/UNVERIFIED items",
    "reflect_evolution": "run reflection and record lesson/feedback/consolidation decisions",
    "context_guard": "record the context blob used for large output",
    "pipeline_stages": "complete pipeline stages with artifact evidence",
}


class ContractError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def contract_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise ContractError("invalid_run_id", "invalid run_id")
    return task_state.logs_dir() / f"contract_{run_id}.json"


def contract_exists(run_id: str) -> bool:
    try:
        return contract_path(run_id).is_file()
    except ContractError:
        return False



@contextmanager
def _contract_lock(run_id: str):
    """Serialize contract writers; the JSON file is the canonical state."""
    path = contract_path(run_id).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

def _save(contract: dict) -> Path:
    path = contract_path(contract["run_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    contract["updated_at"] = _now()
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".contract_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(contract, ensure_ascii=False, indent=2))
            fh.flush()
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def load_contract(run_id: str) -> dict:
    path = contract_path(run_id)
    if not path.is_file():
        raise ContractError("contract_not_found", f"no execution contract for run_id: {run_id}")
    try:
        contract = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ContractError("contract_corrupt", f"corrupt execution contract: {exc}") from exc
    if contract.get("run_id") != run_id or not isinstance(contract.get("requirements"), list):
        raise ContractError("contract_corrupt", "execution contract identity or requirements are invalid")
    if contract.get("version") != 1:
        raise ContractError("contract_version_unsupported", f"unsupported contract version: {contract.get('version')}")
    for req in contract["requirements"]:
        if not isinstance(req, dict) or not all(k in req for k in ("id", "kind", "status", "required_status")):
            raise ContractError("contract_corrupt", "execution contract requirement schema is invalid")
        if req["status"] not in ALL_STATUSES:
            raise ContractError("contract_corrupt", f"invalid requirement status: {req['status']}")
    return contract


def _req(
    req_id: str,
    kind: str,
    title: str,
    *,
    status: str = "pending",
    required_status: str = "verified",
    condition: str = "",
    evidence: list[dict] | None = None,
    meta: dict | None = None,
    na_reason: str | None = None,
) -> dict:
    now = _now()
    return {
        "id": req_id,
        "kind": kind,
        "title": title,
        "required": True,
        "required_status": required_status,
        "status": "not_applicable" if na_reason else status,
        "condition": condition,
        "evidence": evidence or [],
        "meta": meta or {},
        "not_applicable_reason_code": na_reason,
        "created_at": now,
        "updated_at": now,
    }


def _contract_snapshot_digest(contract: dict) -> str:
    snapshot = {
        "version": contract.get("version"),
        "run_id": contract.get("run_id"),
        "task": contract.get("task"),
        "track": contract.get("track"),
        "domain": contract.get("domain"),
        "project_dir": contract.get("project_dir"),
        "target_path": contract.get("target_path"),
        "status": contract.get("status"),
        "requirements": contract.get("requirements"),
    }
    return _digest(snapshot)


def _append_event(
    contract: dict,
    requirement_id: str,
    from_status: str | None,
    to_status: str,
    payload: dict,
    *,
    actor: str = "Muse",
) -> dict:
    events = contract.setdefault("events", [])
    prev_hash = events[-1]["hash"] if events else "GENESIS"
    event = {
        "seq": len(events) + 1,
        "ts": _now(),
        "requirement_id": requirement_id,
        "from_status": from_status,
        "to_status": to_status,
        "actor": actor,
        "evidence_digest": _digest(payload),
        "contract_digest": _contract_snapshot_digest(contract),
        "prev_hash": prev_hash,
    }
    event["hash"] = _digest(event)
    events.append(event)
    contract["head_hash"] = event["hash"]
    return event


def verify_hash_chain(contract: dict) -> tuple[bool, str]:
    prev = "GENESIS"
    for idx, event in enumerate(contract.get("events") or [], start=1):
        if event.get("seq") != idx or event.get("prev_hash") != prev:
            return False, f"event chain broken at seq {idx}"
        body = {k: v for k, v in event.items() if k != "hash"}
        if _digest(body) != event.get("hash"):
            return False, f"event hash mismatch at seq {idx}"
        prev = event["hash"]
    if not contract.get("head_hash") or contract.get("head_hash") != prev:
        return False, "contract head hash mismatch"
    events = contract.get("events") or []
    if not events:
        return False, "contract has no events"
    if events[-1].get("contract_digest") != _contract_snapshot_digest(contract):
        return False, "contract requirements or evidence were modified outside the event chain"
    return True, "ok"


def _existing_project(project_dir: str | None, target_path: str | None) -> tuple[bool, int]:
    roots = []
    if project_dir:
        roots.append(Path(project_dir).expanduser())
    if target_path:
        p = Path(target_path).expanduser()
        roots.append(p if p.is_dir() else p.parent)
    exists = False
    code_files = 0
    code_exts = {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sh", ".json", ".md"}
    for root in roots:
        if root.exists():
            exists = True
        if root.is_dir():
            for path in root.rglob("*"):
                if any(part in {".git", "node_modules", "logs", "__pycache__", ".venv"} for part in path.parts):
                    continue
                if path.is_file() and path.suffix.lower() in code_exts:
                    code_files += 1
                    if code_files >= 20:
                        return exists, code_files
    return exists, code_files


def _memory_item_id(item: dict) -> str:
    kind = str(item.get("type") or "memory")
    raw = item.get("memory_id") or item.get("lesson_id") or item.get("key") or item.get("statement") or item.get("rule") or ""
    return f"{kind}:{raw}"


def create_contract(
    *,
    run_id: str,
    task: str,
    track: str,
    domain_profile: dict,
    dimensions: list[dict],
    skill_candidates: list[dict],
    core_skills: list[dict],
    delivery_skills_loaded: list[dict],
    memory_items: list[dict],
    project_dir: str | None = None,
    target_path: str | None = None,
    direction: str | None = None,
    project_scope: str = "global",
    github_enabled: bool = True,
    github_disabled_by_user: bool = False,
) -> dict:
    """Create and persist the execution contract for a complex task."""
    if contract_exists(run_id):
        existing_contract = load_contract(run_id)
        if existing_contract.get("task") != task or existing_contract.get("version") != 1:
            raise ContractError("contract_mismatch", "existing contract does not match this task")
        ok, reason = verify_hash_chain(existing_contract)
        if not ok:
            raise ContractError("contract_tampered", reason)
        return existing_contract

    existing, code_files = _existing_project(project_dir, target_path)
    domain = domain_profile.get("primary_domain") or "general_mixed"
    ambiguous = bool(domain_profile.get("ambiguous"))
    visual = bool(domain_profile.get("needs_visual_see")) or domain in {"video_media", "web_3d", "web_frontend", "design_ui"}
    if target_path and Path(target_path).suffix.lower() in {".html", ".mp4", ".mov", ".png", ".jpg", ".jpeg"}:
        visual = True
    multi = bool(domain_profile.get("is_batch")) or any(
        word in task for word in ("多模块", "多个子系统", "并行", "批量", "多专家", "fanout")
    )
    loaded_names = [s["name"] for s in core_skills] + [s["name"] for s in delivery_skills_loaded]
    memory_ids = [_memory_item_id(item) for item in memory_items]

    requirements: list[dict] = [
        _req(
            "core_skills", "core_skills", "核心与交付技能实际应用",
            status="loaded",
            evidence=[{
                "type": "skill_load",
                "skills": [
                    {"name": s["name"], "path": s.get("path"), "content_hash": s.get("content_hash"),
                     "chars": s.get("chars"), "summary_only": bool(s.get("summary_only"))}
                    for s in [*core_skills, *delivery_skills_loaded]
                ],
            }],
            meta={"skill_names": loaded_names},
        ),
        _req(
            "domain_routing", "domain_routing", "领域识别与实际路由",
            status="pending" if ambiguous else "verified",
            evidence=[] if ambiguous else [{
                "type": "routing",
                "domain": domain,
                "skill_query": domain_profile.get("recommended_skill_query"),
                "dimension_ids": [d.get("id") for d in dimensions],
                "verifier_flags": domain_profile.get("recommended_verifier_flags") or [],
                "needs_visual_see": visual,
            }],
            meta={"domain_profile": domain_profile, "ambiguous": ambiguous},
            condition="ambiguous domain requires explicit confirmation" if ambiguous else "domain routed into recall, dimensions and acceptance",
        ),
        _req(
            "memory_recall", "memory_recall", "记忆召回应用或淘汰",
            status="discovered" if memory_ids else "pending",
            evidence=[{"type": "memory_recall", "item_ids": memory_ids}] if memory_ids else [],
            meta={"item_ids": memory_ids},
            na_reason=None if memory_ids else "no_memory_items",
        ),
        _req(
            "skill_selection", "skill_selection", "本地技能语义精排",
            status="discovered",
            evidence=[{
                "type": "skill_candidates",
                "candidate_names": [c.get("name") for c in skill_candidates],
                "source": "hybrid_recall",
            }],
            meta={"candidate_names": [c.get("name") for c in skill_candidates]},
        ),
    ]

    for dim in dimensions:
        dim_id = str(dim.get("id") or dim.get("dimension") or "dimension")
        status = str(dim.get("status") or "pending")
        if status not in {"pending", "discovered"}:
            status = "not_applicable" if (status == "not_applicable" and not github_enabled and github_disabled_by_user) else "pending"
        requirements.append(_req(
            f"github:{dim_id}", "github_dimension", f"GitHub维度：{dim.get('dimension')}",
            status=status,
            evidence=[{
                "type": "github_search",
                "source": dim.get("source") or "ecosystem",
                "query": dim.get("github_query"),
                "candidates": dim.get("candidates") or [],
                "error": dim.get("error"),
            }] if status == "discovered" else [],
            meta={
                "dimension": dim.get("dimension"),
                "github_query": dim.get("github_query"),
                "candidates": dim.get("candidates") or [],
            },
            na_reason="user_disabled_github" if (not github_enabled and github_disabled_by_user) else None,
        ))

    requirements.extend([
        _req("blueprint", "blueprint", "执行蓝图与硬验收清单"),
        _req(
            "direction_lock", "direction_lock", "方向锁与项目隔离",
            status="verified" if direction else "pending",
            evidence=[{"type": "direction_lock", "direction": direction, "project_scope": project_scope}] if direction else [],
            meta={"project_scope": project_scope},
        ),
        _req(
            "safety_net", "safety_net", "改代码安全网",
            na_reason=None if existing else "no_existing_target",
            condition="existing target requires backup/shadow/patch evidence",
        ),
        _req(
            "repomap", "repomap", "现有代码仓库地图",
            na_reason=None if code_files >= 5 else "no_existing_codebase",
            condition=f"existing code files observed: {code_files}",
        ),
        _req(
            "orchestration", "orchestration", "多专家编排",
            na_reason=None if multi else "single_agent_scope",
            condition="batch/multi-module task" if multi else "no batch or multi-module condition in task",
        ),
        _req("independent_review", "independent_review", "独立评审与精修"),
        _req("acceptance_verify", "acceptance_verify", "真实构建或测试验收"),
        _req("acceptance_audit", "acceptance_audit", "客观审计"),
        _req(
            "acceptance_see", "acceptance_see", "视觉感知验收",
            na_reason=None if visual else "no_visual_target",
        ),
        _req(
            "verifier_checkpoint", "verifier_checkpoint", "硬断言检查点",
            na_reason=None if track in {"code", "hybrid"} or domain == "video_media" else "no_code_or_media_target",
        ),
        _req(
            "context_guard", "context_guard", "大输出防爆窗",
            na_reason="no_large_output_recorded",
        ),
        _req(
            "pipeline_stages", "pipeline_stages", "流水线阶段证据",
            na_reason="pipeline_not_used",
        ),
        _req(
            "reflect_evolution", "reflect_evolution", "复盘与记忆进化",
            required_status="feedback",
        ),
    ])

    contract = {
        "version": 1,
        "run_id": run_id,
        "task": task,
        "track": track,
        "domain": domain,
        "project_dir": str(Path(project_dir).expanduser().resolve()) if project_dir else None,
        "target_path": str(Path(target_path).expanduser().resolve()) if target_path else None,
        "status": "active",
        "created_at": _now(),
        "updated_at": _now(),
        "requirements": requirements,
        "events": [],
        "head_hash": "GENESIS",
    }
    _append_event(contract, "contract", None, "created", {
        "task": task,
        "domain": domain,
        "requirements": [r["id"] for r in requirements],
    }, actor="ecosystem")
    _save(contract)
    usage_mod.log_feature("contract.created", run_id=run_id, requirements=len(requirements), domain=domain, contract_head=contract.get("head_hash"))
    return contract


def _find(contract: dict, requirement_id: str) -> dict:
    for req in contract["requirements"]:
        if req["id"] == requirement_id:
            return req
    raise ContractError("requirement_not_found", f"requirement not found: {requirement_id}")


def _resolve_path(contract: dict, raw: str) -> Path:
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    candidates = [Path.cwd() / p]
    if contract.get("project_dir"):
        candidates.append(Path(contract["project_dir"]) / p)
    if contract.get("target_path"):
        target = Path(contract["target_path"])
        candidates.append((target if target.is_dir() else target.parent) / p)
    candidates.append(Path.home() / "workspace" / p)
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return candidates[0].resolve()


def _require_text(payload: dict, field: str, *, min_len: int = 1) -> str:
    value = str(payload.get(field) or "").strip()
    if len(value) < min_len:
        raise ContractError("evidence_invalid", f"evidence field {field!r} is required")
    return value


def _validate_evidence_paths(contract: dict, payload: dict) -> None:
    """Any explicit local path in evidence must exist."""
    path_fields = {"path", "report_path", "artifact", "backup_path", "screenshot", "file"}
    stack: list[Any] = [payload]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for key, value in cur.items():
                if key in path_fields and isinstance(value, str) and value.strip():
                    if value.startswith(("http://", "https://")):
                        continue
                    if not _resolve_path(contract, value).exists():
                        raise ContractError("evidence_invalid", f"evidence path does not exist: {value}")
                elif key in {"artifacts", "screenshots", "evidence_paths"} and isinstance(value, list):
                    for item in value:
                        if isinstance(item, str) and not item.startswith(("http://", "https://")):
                            if not _resolve_path(contract, item).exists():
                                raise ContractError("evidence_invalid", f"evidence path does not exist: {item}")
                        else:
                            stack.append(item)
                else:
                    stack.append(value)
        elif isinstance(cur, list):
            stack.extend(cur)


def _validate_payload(contract: dict, req: dict, to_status: str, payload: dict) -> None:
    if not isinstance(payload, dict) or not payload:
        raise ContractError("evidence_invalid", "evidence payload must be a non-empty JSON object")
    _validate_evidence_paths(contract, payload)
    kind = req["kind"]

    if to_status == "not_applicable":
        reason = str(payload.get("reason_code") or "")
        if reason not in NA_ALLOWED.get(kind, set()):
            raise ContractError(
                "evidence_invalid",
                f"requirement {req['id']} cannot be marked not_applicable with reason {reason!r}",
            )
        _require_text(payload, "evidence", min_len=8)
        existing, code_files = _existing_project(contract.get("project_dir"), contract.get("target_path"))
        if kind == "safety_net" and existing:
            raise ContractError("evidence_invalid", "safety_net cannot be NA when target exists")
        if kind == "repomap" and code_files:
            raise ContractError("evidence_invalid", "repomap cannot be NA when code files exist")
        if kind == "verifier_checkpoint" and existing:
            raise ContractError("evidence_invalid", "verifier cannot be NA when target exists")
        if kind == "orchestration" and any(w in contract.get("task", "") for w in ("多模块", "并行", "批量", "多专家")):
            raise ContractError("evidence_invalid", "orchestration cannot be NA for multi-part task")
        if kind in {"context_guard", "pipeline_stages"}:
            raise ContractError("evidence_invalid", f"{kind} NA is system-generated only")
        return
    if to_status == "failed":
        _require_text(payload, "error", min_len=3)
        return

    if kind == "core_skills" and to_status == "verified":
        apps = payload.get("applications")
        if not isinstance(apps, list):
            raise ContractError("evidence_invalid", "core_skills requires applications[]")
        covered = {str(a.get("skill")) for a in apps if isinstance(a, dict)}
        missing = [name for name in req["meta"].get("skill_names", []) if name not in covered]
        if missing:
            raise ContractError("evidence_invalid", f"core skill applications missing: {missing}")
        for app in apps:
            for field in ("skill", "rule", "action", "evidence_ref", "result"):
                _require_text(app, field, min_len=2)
    elif kind == "domain_routing" and to_status == "verified":
        routing = payload.get("routing") if isinstance(payload.get("routing"), dict) else payload
        _require_text(routing, "domain", min_len=2)
        if req["meta"].get("ambiguous"):
            _require_text(routing, "confirmation", min_len=4)
    elif kind == "memory_recall" and to_status == "verified":
        decisions = payload.get("decisions")
        if not isinstance(decisions, list):
            raise ContractError("evidence_invalid", "memory_recall requires decisions[]")
        covered = {str(d.get("item_id")) for d in decisions if isinstance(d, dict)}
        missing = [item for item in req["meta"].get("item_ids", []) if item not in covered]
        if missing:
            raise ContractError("evidence_invalid", f"memory decisions missing: {missing}")
        for decision in decisions:
            if decision.get("decision") not in {"applied", "rejected"}:
                raise ContractError("evidence_invalid", "memory decision must be applied or rejected")
            _require_text(decision, "reason", min_len=4)
    elif kind == "skill" and to_status == "applied":
        rules = payload.get("rules")
        if not isinstance(rules, list) or not rules:
            raise ContractError("evidence_invalid", "skill application requires rules[]")
        for rule in rules:
            for field in ("rule", "action", "target", "verification"):
                _require_text(rule, field, min_len=2)
    elif kind == "skill" and to_status == "verified":
        evidence = payload.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ContractError("evidence_invalid", "skill verification requires evidence[]")
        for item in evidence:
            if not isinstance(item, dict) or not (item.get("path") or item.get("ref")):
                raise ContractError("evidence_invalid", "skill evidence requires path or ref")
            _require_text(item, "result", min_len=2)
    elif kind == "skill" and to_status == "feedback":
        if payload.get("feedback") not in {"useful", "mismatch"}:
            raise ContractError("evidence_invalid", "skill feedback must be useful or mismatch")
        _require_text(payload, "reason", min_len=4)
    elif kind == "github_dimension" and to_status in {"verified", "rejected"}:
        _require_text(payload, "source", min_len=3)
        query = _require_text(payload, "query", min_len=3)
        expected_query = str(req["meta"].get("github_query") or "")
        if expected_query and query != expected_query and expected_query not in query:
            raise ContractError("evidence_invalid", "GitHub query does not match contract dimension query")
        if payload.get("source") == "ecosystem":
            _require_text(payload, "fallback_reason", min_len=8)
        decision = payload.get("decision")
        if to_status == "verified":
            if decision != "adopted":
                raise ContractError("evidence_invalid", "verified GitHub dimension requires decision=adopted")
            _require_text(payload, "repo", min_len=3)
            inspect = payload.get("inspect")
            if not isinstance(inspect, dict):
                raise ContractError("evidence_invalid", "adopted GitHub repo requires inspect{}")
            for field in ("readme", "tree", "manifest"):
                _require_text(inspect, field, min_len=12)
            if not any(name in str(inspect.get("manifest")).lower() for name in ("package.json", "pyproject.toml", "cargo.toml", "go.mod", "requirements", "setup.py", "setup.cfg")):
                raise ContractError("evidence_invalid", "GitHub inspect manifest must name a real dependency manifest")
            for field in ("mechanism", "implementation_target", "comparison"):
                _require_text(payload, field, min_len=16)
            candidate_names = {
                str(c.get("full_name")) for c in (req["meta"].get("candidates") or []) if isinstance(c, dict)
            }
            connector_candidates = {
                str(c.get("full_name") if isinstance(c, dict) else c)
                for c in (payload.get("candidates") or [])
            }
            if payload.get("repo") not in candidate_names | connector_candidates:
                raise ContractError("evidence_invalid", "adopted GitHub repo must come from recorded dimension candidates")
        else:
            if decision not in {"rejected", "no_fit"}:
                raise ContractError("evidence_invalid", "rejected GitHub dimension requires decision=rejected or no_fit")
            _require_text(payload, "reason", min_len=8)
            if "candidates" not in payload:
                raise ContractError("evidence_invalid", "rejected GitHub dimension requires candidates[] (may be empty)")
    elif kind == "blueprint" and to_status == "verified":
        _require_text(payload, "path", min_len=3)
        rules = payload.get("skill_rules")
        if not isinstance(rules, list) or not rules:
            raise ContractError("evidence_invalid", "blueprint requires non-empty skill_rules[]")
    elif kind == "direction_lock" and to_status == "verified":
        _require_text(payload, "direction", min_len=4)
        _require_text(payload, "project_scope", min_len=3)
    elif kind == "safety_net" and to_status == "verified":
        if not any(payload.get(field) for field in ("backup_path", "shadow_commit", "patch_ref", "rollback_ref")):
            raise ContractError("evidence_invalid", "safety_net requires backup_path, shadow_commit, patch_ref, or rollback_ref")
    elif kind == "repomap" and to_status == "verified":
        if not payload.get("report_path") and not payload.get("entries"):
            raise ContractError("evidence_invalid", "repomap requires report_path or entries[]")
        if int(payload.get("file_count") or 0) <= 0 and not payload.get("entries"):
            raise ContractError("evidence_invalid", "repomap requires file_count > 0")
    elif kind == "orchestration" and to_status == "verified":
        nodes = payload.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ContractError("evidence_invalid", "orchestration requires nodes[]")
        for node in nodes:
            _require_text(node, "id", min_len=1)
            _require_text(node, "agent_id", min_len=2)
            if not isinstance(node.get("artifacts"), list) or not node["artifacts"]:
                raise ContractError("evidence_invalid", "each orchestration node requires artifacts[]")
        _require_text(payload, "join_result", min_len=4)
    elif kind == "independent_review" and to_status == "verified":
        _require_text(payload, "reviewer_id", min_len=2)
        _require_text(payload, "report_path", min_len=3)
        findings = payload.get("findings")
        if not isinstance(findings, list) or len(findings) < 3 or any(len(str(f).strip()) < 12 for f in findings):
            raise ContractError("evidence_invalid", "independent review requires at least three substantive findings")
        report_text = _resolve_path(contract, str(payload["report_path"])).read_text(encoding="utf-8", errors="ignore")
        if sum(1 for finding in findings if str(finding)[:40] in report_text) < 3:
            raise ContractError("evidence_invalid", "review report must contain the recorded findings")
        fixes = payload.get("fixes")
        if not isinstance(fixes, list) or len(fixes) < 3:
            raise ContractError("evidence_invalid", "independent review requires a fix record for each finding")
        _require_text(payload, "reverify_result", min_len=8)
        if not any(word in str(payload["reverify_result"]).lower() for word in ("pass", "passed", "通过")):
            raise ContractError("evidence_invalid", "independent review reverify_result must show passing verification")
    elif kind in {"acceptance_verify", "acceptance_audit", "verifier_checkpoint"} and to_status == "verified":
        if payload.get("pass") is not True:
            raise ContractError("evidence_invalid", f"{kind} requires pass=true")
        target = _require_text(payload, "target", min_len=2)
        expected = contract.get("target_path") or contract.get("project_dir")
        if expected:
            target_path = _resolve_path(contract, target)
            expected_path = Path(expected).expanduser().resolve()
            if target_path != expected_path and expected_path not in target_path.parents and target_path not in expected_path.parents:
                raise ContractError("evidence_invalid", f"{kind} target does not match contract target")
        if kind == "acceptance_verify":
            _require_text(payload, "test_command", min_len=3)
    elif kind == "acceptance_see" and to_status == "verified":
        if payload.get("pass") is not True or payload.get("viewed") is not True:
            raise ContractError("evidence_invalid", "acceptance_see requires pass=true and viewed=true")
        shots = payload.get("screenshots")
        if not isinstance(shots, list) or len(shots) < 2:
            raise ContractError("evidence_invalid", "acceptance_see requires desktop and mobile screenshots")
        _require_text(payload, "report_path", min_len=3)
        try:
            report = json.loads(_resolve_path(contract, str(payload["report_path"])).read_text(encoding="utf-8"))
        except Exception as exc:
            raise ContractError("evidence_invalid", f"perception report is not valid JSON: {exc}") from exc
        if report.get("pass") is not True:
            raise ContractError("evidence_invalid", "perception report does not show pass=true")
        report_target = str(report.get("target") or "")
        expected = contract.get("target_path") or contract.get("project_dir")
        if expected and report_target:
            rt = _resolve_path(contract, report_target)
            ep = Path(expected).expanduser().resolve()
            if rt != ep and ep not in rt.parents and rt not in ep.parents:
                raise ContractError("evidence_invalid", "perception report target does not match contract target")
        if report.get("run_id") and report.get("run_id") != contract.get("run_id"):
            raise ContractError("evidence_invalid", "perception report run_id does not match contract")
        reported_shots = {str(Path(str(s)).expanduser().resolve()) for s in report.get("screenshots") or []}
        claimed_shots = {str(_resolve_path(contract, str(s))) for s in shots}
        if not claimed_shots.issubset(reported_shots):
            raise ContractError("evidence_invalid", "claimed screenshots do not match perception report")
    elif kind == "reflect_evolution" and to_status == "feedback":
        _require_text(payload, "report_path", min_len=3)
        for field in ("lesson_decision", "feedback_decision", "consolidate_decision"):
            _require_text(payload, field, min_len=4)
    elif kind == "context_guard" and to_status == "verified":
        _require_text(payload, "blob_id", min_len=3)
    elif kind == "pipeline_stages" and to_status == "verified":
        stages = payload.get("stages")
        if not isinstance(stages, dict) or any(stages.get(s) != "done" for s in ("benchmark", "direction_lock", "build", "verify", "deliver")):
            raise ContractError("evidence_invalid", "pipeline_stages requires all five stages done")


def _transition_allowed(req: dict, to_status: str, payload: dict) -> None:
    current = req["status"]
    if to_status not in ALL_STATUSES:
        raise ContractError("invalid_transition", f"unknown status: {to_status}")
    if current == to_status:
        if current == "verified":
            return
        raise ContractError("invalid_transition", f"requirement {req['id']} is already {to_status}")
    if current == "rejected" and to_status == "pending":
        return
    if current in TERMINAL_SIDE and not (current == "not_applicable" and to_status in {"pending", "discovered"}):
        raise ContractError("invalid_transition", f"requirement {req['id']} is terminal: {current}")
    if to_status == "failed":
        if current in TERMINAL_SIDE:
            raise ContractError("invalid_transition", f"cannot fail terminal requirement {req['id']}")
        return
    if current == "failed":
        if to_status in {"pending", "discovered", "applied"}:
            return
        raise ContractError("invalid_transition", "failed requirement must retry from pending/discovered/applied")
    if to_status in TERMINAL_SIDE:
        if current in {"pending", "discovered", "selected", "loaded"}:
            return
        raise ContractError("invalid_transition", f"cannot move {current} -> {to_status}")
    if current in TERMINAL_SIDE:
        return
    cur_i, to_i = STATUS_ORDER[current], STATUS_ORDER[to_status]
    # A loaded skill found to be a mismatch may go straight to feedback.
    if req["kind"] == "skill" and current == "loaded" and to_status == "feedback" and payload.get("feedback") == "mismatch":
        return
    if to_i != cur_i + 1:
        raise ContractError(
            "invalid_transition",
            f"requirement {req['id']} cannot skip {current} -> {to_status}",
        )


def _advance_requirement_unlocked(
    run_id: str,
    requirement_id: str,
    to_status: str,
    payload: dict,
    *,
    actor: str = "Muse",
) -> dict:
    contract = load_contract(run_id)
    if contract.get("status") == "completed":
        raise ContractError("contract_completed", "completed contract is immutable")
    if contract.get("version") != 1:
        raise ContractError("contract_version_unsupported", f"unsupported contract version: {contract.get('version')}")
    ok, reason = verify_hash_chain(contract)
    if not ok:
        raise ContractError("contract_tampered", reason)
    req = _find(contract, requirement_id)
    if req["kind"] in TOOL_ONLY_KINDS and actor != "ecosystem" and to_status not in {"failed", "not_applicable"}:
        raise ContractError(
            "tool_evidence_required",
            f"requirement {requirement_id} can only be completed by its producing tool",
        )
    _transition_allowed(req, to_status, payload)
    _validate_payload(contract, req, to_status, payload)
    from_status = req["status"]
    evidence = {"type": payload.get("type") or req["kind"], "recorded_at": _now(), **payload}
    req["evidence"].append(evidence)
    req["status"] = to_status
    req["updated_at"] = _now()
    if to_status == "not_applicable":
        req["not_applicable_reason_code"] = payload.get("reason_code")
    event = _append_event(contract, requirement_id, from_status, to_status, payload, actor=actor)
    # Confirming a corrected domain can add its dimension requirements; the
    # original dimensions remain in the contract and must be rejected with
    # evidence rather than silently disappearing.
    if req["kind"] == "domain_routing" and to_status == "verified":
        routing = payload.get("routing") if isinstance(payload.get("routing"), dict) else payload
        for dim in routing.get("dimensions") or []:
            if not isinstance(dim, dict):
                continue
            dim_id = str(dim.get("id") or dim.get("dimension") or "").strip()
            if not dim_id:
                continue
            req_id = f"github:{dim_id}"
            if any(r["id"] == req_id for r in contract["requirements"]):
                continue
            contract["requirements"].append(_req(
                req_id, "github_dimension", f"GitHub维度：{dim.get('dimension') or dim_id}",
                status="pending",
                meta={"dimension": dim.get("dimension") or dim_id,
                      "github_query": dim.get("github_query") or "",
                      "candidates": []},
            ))
            _append_event(contract, req_id, None, "pending", {
                "type": "dimension_added_after_domain_confirmation",
                "dimension": dim,
            }, actor=actor)
    _save(contract)
    usage_mod.log_feature(f"contract.{req['kind']}.{to_status}", run_id=run_id, requirement_id=requirement_id, contract_head=contract.get("head_hash"))
    return {"run_id": run_id, "requirement": req, "event": event, "gate": gate_status(contract)}



def advance_requirement(
    run_id: str,
    requirement_id: str,
    to_status: str,
    payload: dict,
    *,
    actor: str = "Muse",
) -> dict:
    with _contract_lock(run_id):
        return _advance_requirement_unlocked(
            run_id, requirement_id, to_status, payload, actor=actor
        )

def reset_requirement(run_id: str, requirement_id: str, payload: dict) -> dict:
    """Recover a failed/NA/rejected requirement to pending for a real retry."""
    contract = load_contract(run_id)
    req = _find(contract, requirement_id)
    if req["status"] == "pending":
        return {"run_id": run_id, "requirement": req, "gate": gate_status(contract)}
    if req["status"] not in {"failed", "not_applicable", "rejected"}:
        raise ContractError("invalid_transition", f"cannot reset {requirement_id} from {req['status']}")
    return advance_requirement(run_id, requirement_id, "pending", payload, actor="ecosystem")


def activate_requirement(run_id: str, requirement_id: str, payload: dict) -> dict:
    """Move an objective NA requirement back into scope when its condition occurs."""
    contract = load_contract(run_id)
    req = _find(contract, requirement_id)
    if req["status"] != "not_applicable":
        return {"run_id": run_id, "requirement": req, "gate": gate_status(contract)}
    return advance_requirement(run_id, requirement_id, "pending", payload, actor="ecosystem")


def select_skills(run_id: str, payload: dict) -> dict:
    """Semantically select 0-3 candidate skills and load their full text."""
    from . import memory as memory_mod
    from . import skills as skills_mod

    contract = load_contract(run_id)
    req = _find(contract, "skill_selection")
    if req["status"] != "discovered":
        raise ContractError("invalid_transition", f"skill_selection is {req['status']}, not discovered")
    selected = payload.get("selected") or []
    rejected = payload.get("rejected") or []
    if not isinstance(selected, list) or len(selected) > 3:
        raise ContractError("evidence_invalid", "selected must be a list of at most three skills")
    if not selected:
        _require_text(payload, "zero_reason", min_len=8)
    candidate_order = [str(name) for name in req["meta"].get("candidate_names", [])]
    candidate_names = {name.lower() for name in candidate_order}
    if selected and not candidate_names:
        raise ContractError("evidence_invalid", "cannot select skills when recall returned no candidates")
    if not selected and candidate_order:
        rejected_names = {
            str(item.get("name") or "").lower() for item in rejected if isinstance(item, dict)
        }
        top = [name.lower() for name in candidate_order[:3]]
        if not set(top).issubset(rejected_names):
            raise ContractError(
                "evidence_invalid",
                "zero selection must individually reject the top three recall candidates",
            )
    allowed_dimensions = {
        str(r["meta"].get("dimension")) for r in contract["requirements"]
        if r["kind"] == "github_dimension"
    } | {"核心流程", "验收", "评审", "测试", "架构"}
    loaded: list[dict] = []
    seen: set[str] = set()
    for item in selected:
        if not isinstance(item, dict):
            raise ContractError("evidence_invalid", "selected entries must be objects")
        name = _require_text(item, "name", min_len=1)
        _require_text(item, "dimension", min_len=2)
        if item["dimension"] not in allowed_dimensions:
            raise ContractError("evidence_invalid", f"skill dimension is not in contract dimensions: {item['dimension']}")
        _require_text(item, "reason", min_len=8)
        if name.lower() in seen:
            raise ContractError("evidence_invalid", f"duplicate selected skill: {name}")
        seen.add(name.lower())
        if candidate_names and name.lower() not in candidate_names:
            raise ContractError("evidence_invalid", f"selected skill was not in recall candidates: {name}")
        skill = skills_mod.load_skill(name, run_id=run_id)
        if skill.get("summary_only"):
            raise ContractError(
                "summary_only_skill",
                f"skill {name} has no real SKILL.md on disk and cannot count as executed",
            )
        loaded.append({**skill, "dimension": item["dimension"], "selection_reason": item["reason"]})
    for item in rejected:
        if not isinstance(item, dict):
            raise ContractError("evidence_invalid", "rejected entries must be objects")
        name = _require_text(item, "name", min_len=1)
        _require_text(item, "reason", min_len=8)
        if candidate_names and name.lower() not in candidate_names:
            raise ContractError("evidence_invalid", f"rejected skill was not in recall candidates: {name}")

    # Persist selection first, then add one loaded requirement per skill.
    advance_requirement(run_id, "skill_selection", "selected", {
        "type": "skill_selection",
        "selected": [{"name": s["name"], "dimension": s["dimension"], "reason": s["selection_reason"]} for s in loaded],
        "rejected": rejected,
        "zero_reason": payload.get("zero_reason"),
    })
    contract = load_contract(run_id)
    for skill in loaded:
        req_id = f"skill:{skill['name']}"
        if not any(r["id"] == req_id for r in contract["requirements"]):
            contract["requirements"].append(_req(
                req_id, "skill", f"技能实际执行：{skill['name']}",
                status="loaded", required_status="feedback",
                evidence=[{
                    "type": "skill_load",
                    "name": skill["name"],
                    "path": skill.get("path"),
                    "layer": skill.get("layer"),
                    "content_hash": skill.get("content_hash"),
                    "chars": skill.get("chars"),
                    "dimension": skill["dimension"],
                    "selection_reason": skill["selection_reason"],
                }],
                meta={"skill_name": skill["name"], "dimension": skill["dimension"]},
            ))
            _append_event(contract, req_id, "selected", "loaded", {
                "name": skill["name"], "content_hash": skill.get("content_hash"),
            }, actor="ecosystem")
    _save(contract)
    # skill_selection itself is verified once loading has happened (or zero was justified).
    advance_requirement(run_id, "skill_selection", "loaded", {
        "type": "skill_load_summary",
        "loaded": [s["name"] for s in loaded],
        "zero_reason": payload.get("zero_reason"),
    }, actor="ecosystem")
    advance_requirement(run_id, "skill_selection", "applied", {
        "type": "skill_selection_applied",
        "loaded": [s["name"] for s in loaded],
        "note": "selected skills are loaded; each skill requirement tracks application separately",
    }, actor="ecosystem")
    for item in rejected:
        try:
            memory_mod.record_skill_event(item["name"], "mismatch", note=f"run {run_id}: {item['reason']}"[:500])
        except Exception:
            pass
    result = advance_requirement(run_id, "skill_selection", "verified", {
        "type": "skill_selection_verified",
        "loaded": [s["name"] for s in loaded],
        "rejected": rejected,
        "zero_reason": payload.get("zero_reason"),
    }, actor="ecosystem")
    return {"run_id": run_id, "loaded_skills": loaded, "gate": result["gate"]}


def _is_satisfied(req: dict) -> bool:
    if req["status"] == "not_applicable":
        return True
    if req["kind"] == "github_dimension" and req["status"] == "rejected":
        return True
    if req["status"] in STATUS_ORDER and req["required_status"] in STATUS_ORDER:
        return STATUS_ORDER[req["status"]] >= STATUS_ORDER[req["required_status"]]
    return req["status"] == req["required_status"]


def _target_digest(raw: str) -> str:
    root = Path(raw).expanduser().resolve()
    entries = []
    if root.is_file():
        entries.append((root.name, root.stat().st_size, hashlib.sha256(root.read_bytes()).hexdigest() if root.stat().st_size <= 2_000_000 else ""))
    elif root.is_dir():
        for path in sorted(root.rglob("*")):
            if any(part in {".git", "node_modules", "logs", "__pycache__", ".venv", ".pytest_cache", "data"} for part in path.parts):
                continue
            if path.is_file():
                content_hash = ""
                if path.stat().st_size <= 2_000_000:
                    content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                entries.append((str(path.relative_to(root)), path.stat().st_size, content_hash))
    return _digest(entries)


def gate_status(contract_or_run: dict | str, *, exclude_reflect: bool = False) -> dict:
    contract = load_contract(contract_or_run) if isinstance(contract_or_run, str) else contract_or_run
    chain_ok, chain_reason = verify_hash_chain(contract)
    if chain_ok:
        # The head must also exist in the independent usage ledger.  This
        # catches wholesale contract replacement with a recomputed chain.
        try:
            ledger = usage_mod.usage_log_path()
            heads = set()
            if ledger.is_file():
                for line in ledger.read_text(encoding="utf-8", errors="ignore").splitlines():
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if row.get("run_id") == contract["run_id"] and row.get("contract_head"):
                        heads.add(row["contract_head"])
            if contract.get("head_hash") not in heads:
                chain_ok = False
                chain_reason = "contract head is not present in usage ledger"
        except Exception as exc:
            chain_ok = False
            chain_reason = f"usage ledger check failed: {exc}"
    missing = []
    for req in contract["requirements"]:
        if exclude_reflect and req["id"] == "reflect_evolution":
            continue
        stale = False
        if req["kind"] in {"acceptance_verify", "acceptance_audit", "verifier_checkpoint"} and _is_satisfied(req):
            evidence = next((e for e in reversed(req.get("evidence") or []) if e.get("target_digest")), None)
            if evidence and evidence.get("target"):
                try:
                    stale = _target_digest(str(evidence["target"])) != evidence["target_digest"]
                except Exception:
                    stale = True
        if req.get("required", True) and (not _is_satisfied(req) or stale):
            missing.append({
                "id": req["id"],
                "kind": req["kind"],
                "title": req["title"],
                "status": req["status"],
                "required_status": req["required_status"],
                "next_action": (
                    "target changed after acceptance; rerun acceptance"
                    if stale else NEXT_ACTIONS.get(req["kind"], "record evidence for this requirement")
                ),
            })
    return {
        "run_id": contract["run_id"],
        "pass": chain_ok and not missing,
        "hash_chain_ok": chain_ok,
        "hash_chain_reason": chain_reason,
        "missing": missing,
        "requirements": [
            {
                "id": r["id"], "kind": r["kind"], "title": r["title"],
                "status": r["status"], "required_status": r["required_status"],
                "satisfied": _is_satisfied(r),
                "not_applicable_reason_code": r.get("not_applicable_reason_code"),
            }
            for r in contract["requirements"]
        ],
    }


def complete_contract(run_id: str) -> dict:
    with _contract_lock(run_id):
        return _complete_contract_unlocked(run_id)


def _complete_contract_unlocked(run_id: str) -> dict:
    contract = load_contract(run_id)
    if contract.get("status") == "completed":
        return gate_status(contract)
    gate = gate_status(contract)
    if not gate["pass"]:
        raise ContractError("delivery_gate_blocked", f"contract incomplete: {[m['id'] for m in gate['missing']]}")
    contract["status"] = "completed"
    _append_event(contract, "contract", "active", "completed", {"gate": "pass"}, actor="ecosystem")
    _save(contract)
    usage_mod.log_feature("contract.completed", run_id=run_id, contract_head=contract.get("head_hash"))
    return gate_status(contract)


def execution_checklist(contract: dict) -> list[dict]:
    return [
        {
            "item": req["title"],
            "requirement_id": req["id"],
            "status": req["status"],
            "required_status": req["required_status"],
            "done": _is_satisfied(req),
            "next_action": None if _is_satisfied(req) else NEXT_ACTIONS.get(req["kind"]),
        }
        for req in contract["requirements"]
    ]
