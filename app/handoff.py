"""Multi-agent role registry + structured handoff protocol (Phase 4).

Follows strategy doc §7 (Agent teams and handoffs) and §16 Phase 4
(Specialization): specialists split only along stable responsibility
boundaries; handoffs carry structured data, never a free-form summary
and never the whole chat history (§17 anti-pattern: "Passing an
entire chat instead of a structured handoff").

§7 evaluates exactly two things, and `verify_chain` implements
both deterministically:
  1. Was the task delegated to the correct specialist?
     (from_role/to_role are registered roles, never the same role,
     and a reviewer only ever hands back to the coordinator.)
  2. Were the correct facts transferred without losing user updates?
     (fact keys of each packet must survive into the next packet
     and into the final packet.)

Packet shape mirrors the §7 example, with the field names the user
specified (from_role / to_role). `facts` and `evidence` are required
fields: they may be empty, but they may not be omitted.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
from .state import logs_dir
def handoffs_dir() -> Path:
    return logs_dir() / "handoffs"

MAX_HANDOFFS = 6  # anti-ping-pong budget per run_id


class HandoffError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


ROLES: dict[str, dict] = {
    "coordinator": {
        "description": "拆解任务、派发交接、汇总最终结果。不直接写文件、不直接跑命令。",
        "allowed_tools": ["list_docs", "search_docs", "read_doc", "run_parallel", "handoff"],
        "completion_criteria": "所有子任务均有结构化回执，最终结果已汇总且每条结论都有 evidence。",
    },
    "researcher": {
        "description": "纯只读检索与事实核验。只读语料，不写文件、不跑命令、不做裁决。",
        "allowed_tools": ["list_docs", "search_docs", "read_doc", "run_parallel"],
        "completion_criteria": "返回的每条事实都有 evidence（doc_id 或检索结果），冲突处同时列出双方、不自行裁决。",
    },
    "executor": {
        "description": "本地文件读写与命令执行。按交接单执行，不自行扩大范围。",
        "allowed_tools": ["write_file", "delete_file", "run_command", "rollback"],
        "completion_criteria": "每个写/删/命令操作都有 audit 记录，覆写与删除前已备份，可 rollback。",
    },
    "reviewer": {
        "description": "全新上下文独立评审。只读，不改结果，不替执行者修补。",
        "allowed_tools": ["list_docs", "search_docs", "read_doc"],
        "completion_criteria": "输出 pass/fail/uncertain + blocking issues，对照验收标准逐条核对，不沉默修复。",
    },
}


class HandoffPacket(BaseModel):
    """Structured handoff packet (§7 shape, user-specified field names)."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=200)
    from_role: str = Field(min_length=1)
    to_role: str = Field(min_length=1)
    status: Literal["in_progress", "completed", "blocked"]
    facts: dict = Field()
    evidence: list[str] = Field()
    uncertainties: list[str] = Field()
    requested_next_action: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def _roles_must_be_registered_and_different(self):
        if self.from_role not in ROLES:
            raise ValueError(f"unknown from_role: {self.from_role}")
        if self.to_role not in ROLES:
            raise ValueError(f"unknown to_role: {self.to_role}")
        if self.from_role == self.to_role:
            raise ValueError(
                f"self-handoff rejected: from_role == to_role == {self.from_role}"
            )
        return self


def build_brief(run_id: str, seq: int, packet: HandoffPacket) -> dict:
    """Subagent launch brief: role instruction + structured packet only.

    Deliberately contains no chat history, no prior turns, no free-form
    summary. A subagent that needs more context must ask for another
    structured handoff; it must not be handed the whole conversation.
    """
    role = ROLES[packet.to_role]
    return {
        "brief_version": 1,
        "run_id": run_id,
        "handoff_seq": seq,
        "task_id": packet.task_id,
        "to_role": packet.to_role,
        "role_instruction": {
            "role": packet.to_role,
            "responsibilities": role["description"],
            "allowed_tools": list(role["allowed_tools"]),
            "completion_criteria": role["completion_criteria"],
        },
        "packet": packet.model_dump(),
    }


def _handoff_path(run_id: str, seq: int) -> Path:
    return handoffs_dir() / f"{run_id}_{seq}.json"


def list_handoffs(run_id: str) -> list[dict]:
    """All handoffs for a run, in seq order. Each entry: seq + packet."""
    if not handoffs_dir().is_dir():
        return []
    entries: list[dict] = []
    prefix = f"{run_id}_"
    for path in sorted(handoffs_dir().glob(f"{run_id}_*.json")):
        name = path.name
        if not name.startswith(prefix) or not name.endswith(".json"):
            continue
        seq_part = name[len(prefix) : -len(".json")]
        if not seq_part.isdigit():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            packet = HandoffPacket.model_validate(data["packet"])
        except Exception:
            continue
        entries.append({"seq": int(seq_part), "packet": packet, "path": str(path)})
    entries.sort(key=lambda e: e["seq"])
    return entries


def create_handoff(run_id: str, raw_packet: object) -> dict:
    """Validate the contract, enforce the anti-ping-pong budget, persist.

    Returns {"seq", "path", "packet", "brief"}. Raises HandoffError
    with code invalid_handoff / handoff_budget_exceeded.
    """
    if not isinstance(raw_packet, dict):
        raise HandoffError("invalid_handoff", "handoff packet must be a JSON object")
    try:
        packet = HandoffPacket.model_validate(raw_packet)
    except Exception as exc:
        raise HandoffError("invalid_handoff", f"handoff contract rejected: {exc}") from exc

    existing = list_handoffs(run_id)
    if len(existing) >= MAX_HANDOFFS:
        raise HandoffError(
            "handoff_budget_exceeded",
            f"max_handoffs={MAX_HANDOFFS} reached for run {run_id}, "
            "further handoffs rejected (anti-ping-pong budget)",
        )
    seq = len(existing) + 1
    handoffs_dir().mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": run_id,
        "seq": seq,
        "packet": packet.model_dump(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    path = _handoff_path(run_id, seq)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "seq": seq,
        "path": str(path),
        "packet": packet,
        "brief": build_brief(run_id, seq, packet),
    }


def verify_chain(run_id: str) -> dict:
    """Deterministically verify the whole handoff chain (§7's two questions).

    Checks: sequence is contiguous from 1; every from/to role is
    registered and never the same role; a reviewer only hands back
    to the coordinator; every packet carries evidence; fact keys
    survive each step and into the final packet.
    """
    entries = list_handoffs(run_id)
    failures: list[str] = []
    checks: dict[str, bool] = {}

    if not entries:
        return {
            "run_id": run_id,
            "pass": False,
            "chain_length": 0,
            "checks": {"chain_non_empty": False},
            "failures": ["empty_chain: no handoffs for this run"],
        }

    seqs = [e["seq"] for e in entries]
    checks["sequence_contiguous"] = seqs == list(range(1, len(entries) + 1))
    if not checks["sequence_contiguous"]:
        failures.append(f"sequence_gap: seqs are {seqs}, expected 1..{len(entries)}")

    roles_ok = True
    for e in entries:
        p = e["packet"]
        if p.from_role not in ROLES or p.to_role not in ROLES:
            roles_ok = False
        if p.from_role == p.to_role:
            roles_ok = False
    checks["roles_valid"] = roles_ok
    if not roles_ok:
        failures.append("roles_invalid: a handoff uses an unregistered role or self-handoff")

    reviewer_ok = all(
        not (e["packet"].from_role == "reviewer" and e["packet"].to_role != "coordinator")
        for e in entries
    )
    checks["reviewer_hands_back_to_coordinator"] = reviewer_ok
    if not reviewer_ok:
        failures.append(
            "reviewer_routing: a reviewer handed off to someone other than the coordinator"
        )

    evidence_ok = all(len(e["packet"].evidence) > 0 for e in entries)
    checks["evidence_present"] = evidence_ok
    if not evidence_ok:
        failures.append("evidence_missing: a handoff packet carries no evidence")

    facts_preserved = True
    dropped_details: list[dict] = []
    for prev, cur in zip(entries, entries[1:]):
        missing = sorted(set(prev["packet"].facts.keys()) - set(cur["packet"].facts.keys()))
        if missing:
            facts_preserved = False
            dropped_details.append(
                {"from_seq": prev["seq"], "to_seq": cur["seq"], "dropped_keys": missing}
            )
    checks["facts_preserved_step_by_step"] = facts_preserved
    if not facts_preserved:
        failures.append(f"facts_dropped: {dropped_details}")

    first_keys = set(entries[0]["packet"].facts.keys())
    last_keys = set(entries[-1]["packet"].facts.keys())
    checks["facts_complete_first_to_last"] = first_keys <= last_keys
    if not checks["facts_complete_first_to_last"]:
        failures.append(
            f"facts_incomplete: first packet facts {sorted(first_keys)} "
            f"not all present in final packet {sorted(last_keys)}"
        )

    return {
        "run_id": run_id,
        "pass": not failures,
        "chain_length": len(entries),
        "checks": checks,
        "failures": failures,
        "dropped_details": dropped_details,
    }
