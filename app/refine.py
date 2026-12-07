"""DSPy-inspired Refine / BestOfN Candidate Tracker (v7).

Prevents quality regression across iterative polish rounds or parallel
architecture candidates: records each candidate's objective metrics
(audit_score, tests_passed, artifact_path, notes) and deterministically
selects the highest-scoring passing version (`refine best <run_id>`).
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import logs_mgmt


def _refine_path(run_id: str) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise ValueError("invalid run_id")
    return logs_mgmt.get_logs_dir() / f"refine_{run_id}.json"


def _load_candidates(run_id: str) -> list[dict]:
    p = _refine_path(run_id)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_candidates(run_id: str, items: list[dict]) -> None:
    logs_dir = logs_mgmt.get_logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    target = _refine_path(run_id)
    fd, tmp = tempfile.mkstemp(dir=str(logs_dir), prefix=f".refine_{run_id}_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(items, ensure_ascii=False, indent=2))
            f.flush()
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def record_candidate(
    run_id: str,
    *,
    label: str,
    score: float,
    tests_passed: bool,
    artifact: str,
    notes: str = "",
) -> dict:
    if not label or not label.strip():
        raise ValueError("candidate label must not be empty")
    items = _load_candidates(run_id)
    rec = {
        "round": len(items) + 1,
        "label": label.strip()[:100],
        "score": round(float(score), 2),
        "tests_passed": bool(tests_passed),
        "artifact": str(artifact)[:500],
        "notes": (notes or "").strip()[:500],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    items.append(rec)
    _save_candidates(run_id, items)
    return {"run_id": run_id, "recorded": rec, "total_candidates": len(items)}


def best_candidate(run_id: str) -> dict:
    items = _load_candidates(run_id)
    if not items:
        return {"run_id": run_id, "total_candidates": 0, "best": None}
    # Passing tests strictly outrank failing tests, then highest objective score, then latest round.
    ranked = sorted(
        items,
        key=lambda c: (1 if c["tests_passed"] else 0, float(c["score"]), int(c["round"])),
        reverse=True,
    )
    return {
        "run_id": run_id,
        "total_candidates": len(items),
        "best": ranked[0],
        "all_candidates": ranked,
    }
