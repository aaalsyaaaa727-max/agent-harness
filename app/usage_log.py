"""Unified feature-usage ledger (v10.6).

Every ecosystem feature invocation appends one JSON line so usage counts
are auditable instead of guessed. Override path with
AGENT_FEATURE_USAGE_LOG; when AGENT_MEMORY_DB points elsewhere (tests),
the ledger sits beside it.
"""
from __future__ import annotations

import collections
import json
import os
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def usage_log_path() -> Path:
    override = os.environ.get("AGENT_FEATURE_USAGE_LOG")
    if override:
        return Path(override).expanduser()
    mem_db = os.environ.get("AGENT_MEMORY_DB")
    if mem_db:
        return Path(mem_db).expanduser().parent / "feature_usage.jsonl"
    return PROJECT_ROOT / "logs" / "feature_usage.jsonl"


def log_feature(feature: str, *, run_id: str | None = None, **meta) -> None:
    try:
        path = usage_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "feature": feature,
            "run_id": run_id,
            **{k: v for k, v in meta.items() if v is not None},
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def feature_stats() -> dict:
    path = usage_log_path()
    counts: collections.Counter = collections.Counter()
    total = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                row = json.loads(line)
            except Exception:
                continue
            counts[str(row.get("feature") or "unknown")] += 1
            total += 1
    return {"total": total, "by_feature": dict(sorted(counts.items())), "log": str(path)}
