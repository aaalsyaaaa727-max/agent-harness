"""Structured JSONL tracing. No env vars, no secrets, ever.

Only validated tool args / final payloads (already schema-checked)
are written, truncated to 500 chars. Never log os.environ.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
TRACE_FILE = LOGS_DIR / "traces.jsonl"

MODEL_VERSION = "phase1-local-cli (no external model call; Muse is the brain in chat)"


def _safe_args(args: Any) -> Any:
    if args is None:
        return None
    if isinstance(args, dict):
        out: dict[str, Any] = {}
        for k, v in args.items():
            if isinstance(v, str):
                out[str(k)] = v[:500]
            else:
                out[str(k)] = v
        return out
    if isinstance(args, str):
        return args[:500]
    return str(args)[:500]


def append_trace(
    *,
    run_id: str,
    step: int,
    event: str,
    tool_name: str | None = None,
    args: Any = None,
    latency_ms: float | None = None,
    stop_reason: str | None = None,
    status: str | None = None,
    result_doc_ids: list[str] | None = None,
    trace_id_suffix: str | None = None,
) -> dict:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    trace_id = f"{run_id}-{step:02d}-{event}"
    if trace_id_suffix:
        trace_id = f"{trace_id}-{trace_id_suffix}"
    record = {
        "run_id": run_id,
        "trace_id": trace_id,
        "step": step,
        "event": event,
        "tool_name": tool_name,
        "args": _safe_args(args),
        "result_doc_ids": result_doc_ids or [],
        "latency_ms": latency_ms,
        "stop_reason": stop_reason,
        "status": status,
        "model_version": MODEL_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    with TRACE_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record
