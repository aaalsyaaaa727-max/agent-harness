"""Layered memory (Phase 5, strategy §9).

§9: do NOT put all memory into one vector store. Exact facts and
semantic understanding are stored separately and never blended:

- structured_facts: precise facts, synchronous read/write,
  key-based query (SQL table).
- semantic_memories: stable preferences and patterns, with
  provenance (source_run_ids), confidence, and expiry (TTL).
  Retrieval here is keyword match over statements (no vector
  store, no external API); ordering is confidence first.

Session lifecycle (§9): session start loads exact facts from SQL
and retrieves relevant semantic memories into a bounded context
(`memory context`); confirmed facts are written synchronously;
users can inspect, correct, and delete at any time via the CLI.

Storage: SQLite at data/memory.db (stdlib sqlite3 only). Tests
point AGENT_MEMORY_DB at a tmp_path file so the real DB is never
touched by tests.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "memory.db"


class MemoryError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def get_db_path() -> Path:
    raw = os.environ.get("AGENT_MEMORY_DB", "").strip()
    if raw:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else PROJECT_ROOT / p
    return DEFAULT_DB_PATH


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _is_expired(expires_at: str | None, now: datetime | None = None) -> bool:
    exp = _parse_iso(expires_at)
    if exp is None:
        return False
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp <= (now or datetime.now(timezone.utc))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS structured_facts (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS semantic_memories (
    memory_id TEXT PRIMARY KEY,
    statement TEXT NOT NULL,
    confidence REAL NOT NULL,
    source_run_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    last_confirmed_at TEXT NOT NULL,
    expires_at TEXT,
    sensitivity TEXT NOT NULL DEFAULT 'low'
);
CREATE TABLE IF NOT EXISTS lessons (
    lesson_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    mistake TEXT NOT NULL,
    rule TEXT NOT NULL,
    source_run_id TEXT,
    created_at TEXT NOT NULL
);
"""


def init_db(path: Path | None = None) -> Path:
    db_path = path or get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(_SCHEMA)
    return db_path


def _connect() -> sqlite3.Connection:
    db_path = init_db()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _fact_row(row: sqlite3.Row) -> dict:
    return {
        "key": row["key"],
        "value": row["value"],
        "source": row["source"],
        "updated_at": row["updated_at"],
    }


def _memory_row(row: sqlite3.Row) -> dict:
    return {
        "memory_id": row["memory_id"],
        "statement": row["statement"],
        "confidence": row["confidence"],
        "source_run_ids": json.loads(row["source_run_ids"] or "[]"),
        "created_at": row["created_at"],
        "last_confirmed_at": row["last_confirmed_at"],
        "expires_at": row["expires_at"],
        "sensitivity": row["sensitivity"],
    }


# ---------------------------------------------------------------- facts
def fact_set(key: str, value: str, source: str = "") -> dict:
    key = (key or "").strip()
    if not key or len(key) > 200:
        raise MemoryError("invalid_fact", "fact key must be 1-200 characters")
    if len(value) > 10000:
        raise MemoryError("invalid_fact", "fact value is too long (max 10000 chars)")
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO structured_facts (key, value, source, updated_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (key, value, source, now),
        )
    return {"key": key, "value": value, "source": source, "updated_at": now}


def fact_get(key: str) -> dict:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM structured_facts WHERE key = ?", (key,)
        ).fetchone()
    if row is None:
        raise MemoryError("fact_not_found", f"no such fact: {key}")
    return _fact_row(row)


def fact_list() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM structured_facts ORDER BY key").fetchall()
    return [_fact_row(r) for r in rows]


def fact_delete(key: str) -> dict:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM structured_facts WHERE key = ?", (key,))
    if cur.rowcount == 0:
        raise MemoryError("fact_not_found", f"no such fact: {key}")
    return {"key": key, "deleted": True}


# ---------------------------------------------------------------- semantic
class SemanticAddArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)
    source_run_ids: list[str] = Field(default_factory=list)
    sensitivity: Literal["low", "medium", "high"] = "low"
    expires_at: str | None = None

    @field_validator("expires_at")
    @classmethod
    def _expires_must_be_iso(cls, v: str | None) -> str | None:
        if v is not None and _parse_iso(v) is None:
            raise ValueError("expires_at must be an ISO 8601 timestamp or null")
        return v


def semantic_add(args: SemanticAddArgs) -> dict:
    memory_id = uuid.uuid4().hex[:12]
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO semantic_memories"
            " (memory_id, statement, confidence, source_run_ids,"
            "  created_at, last_confirmed_at, expires_at, sensitivity)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                memory_id,
                args.statement,
                args.confidence,
                json.dumps(args.source_run_ids, ensure_ascii=False),
                now,
                now,
                args.expires_at,
                args.sensitivity,
            ),
        )
    return {
        "memory_id": memory_id,
        "statement": args.statement,
        "confidence": args.confidence,
        "source_run_ids": list(args.source_run_ids),
        "created_at": now,
        "last_confirmed_at": now,
        "expires_at": args.expires_at,
        "sensitivity": args.sensitivity,
    }


def _all_memories() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM semantic_memories"
            " ORDER BY confidence DESC, created_at DESC"
        ).fetchall()
    return [_memory_row(r) for r in rows]


def semantic_list(include_expired: bool = False) -> list[dict]:
    mems = _all_memories()
    if include_expired:
        return mems
    return [m for m in mems if not _is_expired(m["expires_at"])]


def semantic_search(query: str) -> list[dict]:
    tokens = [t for t in (query or "").lower().split() if t]
    mems = semantic_list(include_expired=False)
    if not tokens:
        return mems
    return [m for m in mems if any(t in m["statement"].lower() for t in tokens)]


def semantic_get(memory_id: str) -> dict:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM semantic_memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()
    if row is None:
        raise MemoryError("memory_not_found", f"no such memory: {memory_id}")
    return _memory_row(row)


def semantic_confirm(memory_id: str) -> dict:
    record = semantic_get(memory_id)  # raises if missing
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "UPDATE semantic_memories SET last_confirmed_at = ? WHERE memory_id = ?",
            (now, memory_id),
        )
    record["last_confirmed_at"] = now
    return record


def semantic_delete(memory_id: str) -> dict:
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM semantic_memories WHERE memory_id = ?", (memory_id,)
        )
    if cur.rowcount == 0:
        raise MemoryError("memory_not_found", f"no such memory: {memory_id}")
    return {"memory_id": memory_id, "deleted": True}


# ---------------------------------------------------------------- lessons
def _lesson_row(row: sqlite3.Row) -> dict:
    return {
        "lesson_id": row["lesson_id"],
        "domain": row["domain"],
        "mistake": row["mistake"],
        "rule": row["rule"],
        "source_run_id": row["source_run_id"],
        "created_at": row["created_at"],
    }


def lesson_add(domain: str, mistake: str, rule: str, source_run_id: str | None = None) -> dict:
    """Record a mistake -> rule lesson (the '错题本').

    Lessons are recalled by `build_context` so the same mistake is
    not repeated; they carry no expiry — delete or correct them
    explicitly when the rule no longer applies.
    """
    domain = (domain or "").strip()
    mistake = (mistake or "").strip()
    rule = (rule or "").strip()
    if not domain or len(domain) > 100:
        raise MemoryError("invalid_lesson", "domain must be 1-100 characters")
    if not mistake or len(mistake) > 2000:
        raise MemoryError("invalid_lesson", "mistake must be 1-2000 characters")
    if not rule or len(rule) > 2000:
        raise MemoryError("invalid_lesson", "rule must be 1-2000 characters")
    lesson_id = uuid.uuid4().hex[:12]
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO lessons"
            " (lesson_id, domain, mistake, rule, source_run_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (lesson_id, domain, mistake, rule, source_run_id, now),
        )
    return {
        "lesson_id": lesson_id,
        "domain": domain,
        "mistake": mistake,
        "rule": rule,
        "source_run_id": source_run_id,
        "created_at": now,
    }


def lesson_list(domain: str | None = None) -> list[dict]:
    with _connect() as conn:
        if domain:
            rows = conn.execute(
                "SELECT * FROM lessons WHERE domain = ? ORDER BY created_at DESC",
                (domain,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM lessons ORDER BY created_at DESC").fetchall()
    return [_lesson_row(r) for r in rows]


def lesson_search(query: str) -> list[dict]:
    tokens = [t for t in (query or "").lower().split() if t]
    if not tokens:
        return lesson_list()
    matched: list[dict] = []
    for lesson in lesson_list():
        haystack = f"{lesson['domain']} {lesson['mistake']} {lesson['rule']}".lower()
        if any(t in haystack for t in tokens):
            matched.append(lesson)
    return matched


def lesson_delete(lesson_id: str) -> dict:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM lessons WHERE lesson_id = ?", (lesson_id,))
    if cur.rowcount == 0:
        raise MemoryError("lesson_not_found", f"no such lesson: {lesson_id}")
    return {"lesson_id": lesson_id, "deleted": True}


# ---------------------------------------------------------------- context
def build_context(query: str | None = None, limit: int = 5) -> dict:
    """Session-start context block: exact facts, then relevant
    lessons (avoid-repeat-mistake rules), then relevant unexpired
    semantic memories — bounded by `limit` total items (facts first)."""
    if limit < 1:
        raise MemoryError("invalid_context", "limit must be >= 1")
    facts = fact_list()
    lessons = lesson_search(query) if query else lesson_list()
    mems = semantic_search(query) if query else semantic_list(include_expired=False)
    items: list[dict] = []
    for f in facts:
        items.append({"type": "fact", **f})
    for lesson in lessons:
        items.append({"type": "lesson", **lesson})
    for m in mems:
        items.append({"type": "semantic_memory", **m})
    items = items[:limit]
    facts_in = [i for i in items if i["type"] == "fact"]
    lessons_in = [i for i in items if i["type"] == "lesson"]
    mems_in = [i for i in items if i["type"] == "semantic_memory"]
    lines = ["# Session context (agent-harness memory)"]
    if facts_in:
        lines.append("## Exact facts")
        for f in facts_in:
            lines.append(f"- {f['key']}: {f['value']} (source: {f['source']})")
    if lessons_in:
        lines.append("## Lessons learned (avoid these mistakes)")
        for lesson in lessons_in:
            lines.append(
                f"- [{lesson['domain']}] {lesson['rule']}"
                f"（踩过的坑：{lesson['mistake']}）"
            )
    if mems_in:
        lines.append("## Semantic memories")
        for m in mems_in:
            lines.append(
                f"- {m['statement']} "
                f"[confidence {m['confidence']}, sensitivity {m['sensitivity']}, "
                f"sources: {', '.join(m['source_run_ids']) or 'none'}]"
            )
    if not items:
        lines.append("(no facts or memories stored yet)")
    return {
        "query": query,
        "limit": limit,
        "total": len(items),
        "facts": facts_in,
        "lessons": lessons_in,
        "semantic_memories": mems_in,
        "items": items,
        "context_text": "\n".join(lines),
    }
