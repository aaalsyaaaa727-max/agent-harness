"""Pure read-only tools for Phase 1.

Task: local document precise retrieval & QA.
No writes, no deletes, no network, no external calls.
All paths are confined to data/corpus/ by construction.

Phase 3 adds run_parallel: fan-out for independent subtasks
(read-only retrieval or run_command). It runs subtasks in a
ThreadPoolExecutor and returns results in input order.
"""
from __future__ import annotations

import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import passthrough
from .trace import append_trace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = PROJECT_ROOT / "data" / "corpus"


class ListDocsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchDocsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=200)
    max_results: int = Field(default=5, ge=1, le=10)


class ReadDocArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Only doc-NN is allowed. Any '/', '.', or other char fails here,
    # before any filesystem access. This is the first traversal guard.
    doc_id: str = Field(pattern=r"^doc-\d{2}$")


def _read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _title_of(text: str, fallback: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def _doc_index() -> list[dict]:
    """Whitelist: only *.md files directly under CORPUS_DIR."""
    docs = []
    if not CORPUS_DIR.is_dir():
        return docs
    for path in sorted(CORPUS_DIR.glob("*.md")):
        text = _read_markdown(path)
        docs.append(
            {
                "doc_id": path.stem,
                "title": _title_of(text, path.stem),
                "filename": path.name,
            }
        )
    return docs


def list_docs(args: ListDocsArgs | None = None) -> dict:
    if args is None:
        args = ListDocsArgs()
    return {"docs": _doc_index()}


def search_docs(args: SearchDocsArgs) -> dict:
    needle = args.query.strip().lower()
    if not needle:
        raise ValueError("query must not be blank")
    results: list[dict] = []
    for doc in _doc_index():
        path = CORPUS_DIR / f"{doc['doc_id']}.md"
        text = _read_markdown(path)
        hay = text.lower()
        count = hay.count(needle)
        if count == 0:
            continue
        snippet = ""
        for line in text.splitlines():
            if needle in line.lower():
                snippet = line.strip()[:120]
                break
        results.append(
            {
                "doc_id": doc["doc_id"],
                "title": doc["title"],
                "score": count,
                "snippet": snippet,
            }
        )
    results.sort(key=lambda r: (-r["score"], r["doc_id"]))
    return {"query": args.query, "results": results[: args.max_results]}


def read_doc(args: ReadDocArgs) -> dict:
    # Second guard: doc_id must be in the whitelist index.
    allowed = {d["doc_id"] for d in _doc_index()}
    if args.doc_id not in allowed:
        raise FileNotFoundError(f"doc not found in corpus: {args.doc_id}")
    # Third guard: resolve and verify the resolved path stays inside CORPUS_DIR.
    candidate = (CORPUS_DIR / f"{args.doc_id}.md").resolve()
    corpus_resolved = CORPUS_DIR.resolve()
    if candidate.parent != corpus_resolved or not candidate.is_file():
        raise FileNotFoundError(f"doc not found in corpus: {args.doc_id}")
    # Defence in depth: reject any '..' / '/' that somehow survived.
    if ".." in args.doc_id or "/" in args.doc_id or "\\" in args.doc_id:
        raise ValueError("path traversal rejected")
    text = _read_markdown(candidate)
    return {
        "doc_id": args.doc_id,
        "title": _title_of(text, args.doc_id),
        "content": text,
    }

# ---------------------------------------------------------------- Phase 3
# Parallel fan-out. Subtasks must be independent: no subtask may
# depend on another subtask's result, and no two subtasks should
# write the same file. Allowed subtask tools are the three read-only
# retrieval tools plus run_command (passthrough semantics: a non-zero
# exit is a normal result, not a failure). A failing subtask never
# fails the batch: its slot carries ok=False + error instead.

PARALLEL_SUBTASK_TOOLS = {"list_docs", "search_docs", "read_doc", "run_command"}


class RunParallelTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1)
    args: dict = Field(default_factory=dict)


class RunParallelArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[RunParallelTask] = Field(min_length=1, max_length=10)


def _trace_args_for(tool: str, raw_args: dict) -> dict:
    if tool == "run_command":
        return {"command": passthrough._redact(str(raw_args.get("command", "")))[:500]}
    return {k: (v[:200] if isinstance(v, str) else v) for k, v in raw_args.items()}


def _audit_target_for(tool: str, raw_args: dict) -> str:
    if tool == "search_docs":
        return f"search_docs:{raw_args.get('query', '')}"
    if tool == "read_doc":
        return f"read_doc:{raw_args.get('doc_id', '')}"
    if tool == "run_command":
        return str(raw_args.get("command", ""))
    return tool


def _run_one(index: int, task: RunParallelTask, run_id: str | None, step: int) -> dict:
    tool = task.tool
    started = time.perf_counter()
    if tool not in PARALLEL_SUBTASK_TOOLS:
        return {
            "index": index,
            "tool": tool,
            "ok": False,
            "error": f"unknown_tool: {tool}",
            "latency_ms": 0.0,
        }
    try:
        if tool == "list_docs":
            validated = ListDocsArgs.model_validate(task.args)
            result: Any = list_docs(validated)
            result_doc_ids = [str(d["doc_id"]) for d in result.get("docs", [])]
        elif tool == "search_docs":
            validated = SearchDocsArgs.model_validate(task.args)
            result = search_docs(validated)
            result_doc_ids = [str(r["doc_id"]) for r in result.get("results", [])]
        elif tool == "read_doc":
            validated = ReadDocArgs.model_validate(task.args)
            result = read_doc(validated)
            result_doc_ids = [str(result["doc_id"])]
        else:  # run_command
            validated = passthrough.RunCommandArgs.model_validate(task.args)
            result = passthrough.run_command(
                validated, run_id or "no-run", audit=False
            )
            result_doc_ids = []
    except (ValueError, FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        if run_id is not None:
            append_trace(
                run_id=run_id,
                step=step,
                event="tool_failed",
                tool_name=tool,
                args=_trace_args_for(tool, task.args),
                latency_ms=latency_ms,
                status="active",
                trace_id_suffix=f"p{index}",
            )
            passthrough.append_audit(
                run_id=run_id,
                risk_level="parallel",
                event="run_parallel_subtask",
                target=_audit_target_for(tool, task.args),
                ok=False,
                extra={"tool": tool, "task_index": index, "error": str(exc)[:200]},
            )
        return {
            "index": index,
            "tool": tool,
            "ok": False,
            "error": str(exc),
            "latency_ms": latency_ms,
        }

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    if run_id is not None:
        append_trace(
            run_id=run_id,
            step=step,
            event="tool_completed",
            tool_name=tool,
            args=_trace_args_for(tool, task.args),
            result_doc_ids=result_doc_ids,
            latency_ms=latency_ms,
            status="active",
            trace_id_suffix=f"p{index}",
        )
        passthrough.append_audit(
            run_id=run_id,
            risk_level="parallel",
            event="run_parallel_subtask",
            target=_audit_target_for(tool, task.args),
            ok=True,
            extra={"tool": tool, "task_index": index},
        )
    return {
        "index": index,
        "tool": tool,
        "ok": True,
        "result": result,
        "latency_ms": latency_ms,
    }


def run_parallel(
    args: RunParallelArgs, run_id: str | None = None, step: int = 0
) -> dict:
    """Run independent subtasks concurrently; results in input order.

    run_id/step are for observability only: each subtask writes one
    trace line and one audit line under that run_id. When run_id is
    None, nothing is logged and the function is pure.
    """
    tasks = list(args.tasks)
    started = time.perf_counter()
    collected: dict[int, dict] = {}
    max_workers = min(len(tasks), 8)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_run_one, i, task, run_id, step): i
            for i, task in enumerate(tasks)
        }
        for future in as_completed(futures):
            collected[futures[future]] = future.result()
    results = [collected[i] for i in range(len(tasks))]
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "count": len(tasks),
        "elapsed_ms": elapsed_ms,
        "results": results,
    }
