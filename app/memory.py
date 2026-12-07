"""Layered memory (Phase 5, strategy §9) — upgraded v8 (SQLite FTS5 + Consolidation).

v8 upgrades (zero external dependencies, pure Python stdlib sqlite3):
- SQLite FTS5 BM25 full-text index (`semantic_fts` + `lessons_fts`) with
  pre-segmented Chinese 2-gram + English tokens so Chinese/English mixed
  queries get fast, accurate BM25 ranking even at thousands of memories
  (gracefully falls back to token scoring if SQLite FTS5 is unavailable).
- Automatic memory consolidation (`consolidate_memories(dry_run=True)`):
  detects & prunes expired semantic memories, merges near-duplicate
  semantic statements (Jaccard >= 0.78, combining `source_run_ids` and
  keeping highest confidence), and deduplicates identical lessons.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "memory.db"

_EN_TOK_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ZH_STOP = {"的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "一个", "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己", "这", "帮我", "一下", "如何", "怎么", "什么"}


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


def _tokenize_search(query: str) -> list[str]:
    q = (query or "").lower().strip()
    if not q:
        return []
    tokens: list[str] = []

    def _add(t: str) -> None:
        t = t.strip()
        if t and t not in _ZH_STOP and t not in tokens:
            tokens.append(t)

    for raw in q.split():
        if raw:
            _add(raw)
    for w in _EN_TOK_RE.findall(q):
        if len(w) >= 2:
            _add(w)
    for run in _ZH_RUN_RE.findall(q):
        _add(run)
        if len(run) >= 3:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in _ZH_STOP:
                    _add(bg)
    return tokens


def _index_text(raw: str) -> str:
    """Produce space-separated Chinese 2-grams + English words for FTS5."""
    toks = _tokenize_search(raw)
    return " ".join(toks)


def _fts_query(query: str) -> str:
    toks = _tokenize_search(query)
    if not toks:
        return ""
    # Escape double quotes and join with OR for broad FTS5 BM25 recall
    parts = ['"' + t.replace('"', "") + '"' for t in toks[:12] if t.replace('"', "")]
    return " OR ".join(parts)


def _match_score(haystack: str, tokens: list[str]) -> float:
    hay = haystack.lower()
    score = 0.0
    for tok in tokens:
        if tok in hay:
            score += 2.0 if len(tok) >= 3 else 1.0
    return score


_SCHEMA = """
CREATE TABLE IF NOT EXISTS structured_facts (
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'global',
    PRIMARY KEY (key, scope)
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
CREATE TABLE IF NOT EXISTS skill_usage (
    skill_name TEXT PRIMARY KEY,
    load_count INTEGER NOT NULL DEFAULT 0,
    promote_count INTEGER NOT NULL DEFAULT 0,
    useful_count INTEGER NOT NULL DEFAULT 0,
    mismatch_count INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT NOT NULL,
    last_note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS fact_history (
    history_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    valid_from TEXT NOT NULL,
    invalidated_at TEXT NOT NULL,
    superseded_by TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'global'
);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS semantic_fts USING fts5(
    memory_id UNINDEXED,
    tokens
);
CREATE VIRTUAL TABLE IF NOT EXISTS lessons_fts USING fts5(
    lesson_id UNINDEXED,
    tokens
);
"""


def _ensure_temporal_columns(conn: sqlite3.Connection) -> None:
    """Auto-migrate semantic_memories with temporal validity columns (v9, Graphiti-inspired)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(semantic_memories)").fetchall()}
    for col, ddl in (
        ("valid_from", "ALTER TABLE semantic_memories ADD COLUMN valid_from TEXT"),
        ("invalidated_at", "ALTER TABLE semantic_memories ADD COLUMN invalidated_at TEXT"),
        ("superseded_by", "ALTER TABLE semantic_memories ADD COLUMN superseded_by TEXT"),
    ):
        if col not in cols:
            conn.execute(ddl)


def _norm_scope(scope: str | None) -> str:
    """Normalize scope strings so `Video_Demo`, `video demo`, `project:video-demo` all unify."""
    raw = (scope or "").strip()
    if not raw or raw.lower() == "global":
        return "global"
    if raw.lower() == "all":
        return "all"
    if len(raw) > 120:
        raise MemoryError("invalid_scope", "scope must be <= 120 characters")
    if ":" in raw:
        prefix, slug = raw.split(":", 1)
        prefix = re.sub(r"[^a-z0-9]+", "-", prefix.strip().lower()).strip("-") or "project"
    else:
        prefix, slug = "project", raw
    clean_slug = re.sub(r"[\s_]+", "-", slug.strip().lower())
    clean_slug = re.sub(r"[^a-z0-9一-鿿\-]+", "-", clean_slug).strip("-")
    if not clean_slug:
        return "global"
    return f"{prefix}:{clean_slug}"


def _ensure_scope_migration(conn: sqlite3.Connection) -> None:
    """Auto-migrate legacy single-PK structured_facts -> composite PK (key, scope),
    and ensure semantic_memories & fact_history have scope columns (v9.1 optimal)."""
    # 1) semantic_memories.scope
    sem_cols = {r[1] for r in conn.execute("PRAGMA table_info(semantic_memories)").fetchall()}
    if "scope" not in sem_cols:
        conn.execute("ALTER TABLE semantic_memories ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'")

    # 2) fact_history.scope
    fh_cols = {r[1] for r in conn.execute("PRAGMA table_info(fact_history)").fetchall()}
    if "scope" not in fh_cols:
        conn.execute("ALTER TABLE fact_history ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'")

    # 3) structured_facts: check if PK is already composite (key, scope)
    sf_info = conn.execute("PRAGMA table_info(structured_facts)").fetchall()
    sf_cols = {r[1] for r in sf_info}
    pk_cols = [r[1] for r in sf_info if r[5] > 0]
    if "scope" not in sf_cols or set(pk_cols) != {"key", "scope"}:
        conn.execute("ALTER TABLE structured_facts RENAME TO _structured_facts_old_v91")
        conn.execute(
            """CREATE TABLE structured_facts (
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'global',
                PRIMARY KEY (key, scope)
            )"""
        )
        if "scope" in sf_cols:
            conn.execute(
                "INSERT OR REPLACE INTO structured_facts (key, value, source, updated_at, scope)"
                " SELECT key, value, source, updated_at, COALESCE(NULLIF(scope, ''), 'global')"
                " FROM _structured_facts_old_v91"
            )
        else:
            conn.execute(
                "INSERT OR REPLACE INTO structured_facts (key, value, source, updated_at, scope)"
                " SELECT key, value, source, updated_at, 'global' FROM _structured_facts_old_v91"
            )
        conn.execute("DROP TABLE _structured_facts_old_v91")


def _scope_allows(row_scope: str | None, requested_scope: str | None) -> bool:
    rs = _norm_scope(row_scope)
    if requested_scope is None or requested_scope.strip() == "":
        return rs == "global"
    req = _norm_scope(requested_scope)
    if req == "all":
        return True
    if req == "global":
        return rs == "global"
    return rs in ("global", req)


def _ensure_fts(conn: sqlite3.Connection) -> bool:
    try:
        conn.executescript(_FTS_SCHEMA)
        # Backfill FTS tables if existing rows are missing from index
        sem_cnt = conn.execute("SELECT COUNT(*) FROM semantic_memories").fetchone()[0]
        fts_cnt = conn.execute("SELECT COUNT(*) FROM semantic_fts").fetchone()[0]
        if sem_cnt > 0 and fts_cnt == 0:
            for r in conn.execute("SELECT memory_id, statement FROM semantic_memories").fetchall():
                conn.execute("INSERT INTO semantic_fts (memory_id, tokens) VALUES (?, ?)", (r[0], _index_text(r[1])))
        les_cnt = conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]
        lfts_cnt = conn.execute("SELECT COUNT(*) FROM lessons_fts").fetchone()[0]
        if les_cnt > 0 and lfts_cnt == 0:
            for r in conn.execute("SELECT lesson_id, domain, mistake, rule FROM lessons").fetchall():
                conn.execute(
                    "INSERT INTO lessons_fts (lesson_id, tokens) VALUES (?, ?)",
                    (r[0], _index_text(f"{r[1]} {r[2]} {r[3]}")),
                )
        return True
    except sqlite3.OperationalError:
        return False


def init_db(path: Path | None = None) -> Path:
    db_path = path or get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path), timeout=10.0) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.executescript(_SCHEMA)
        _ensure_temporal_columns(conn)
        _ensure_scope_migration(conn)
        _ensure_fts(conn)
    return db_path


def _connect() -> sqlite3.Connection:
    db_path = init_db()
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.row_factory = sqlite3.Row
    return conn


def _fact_row(row: sqlite3.Row) -> dict:
    return {
        "key": row["key"],
        "value": row["value"],
        "source": row["source"],
        "updated_at": row["updated_at"],
        "scope": row["scope"] if "scope" in row.keys() else "global",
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
        "valid_from": row["valid_from"] if "valid_from" in row.keys() else row["created_at"],
        "invalidated_at": row["invalidated_at"] if "invalidated_at" in row.keys() else None,
        "superseded_by": row["superseded_by"] if "superseded_by" in row.keys() else None,
        "scope": row["scope"] if "scope" in row.keys() else "global",
    }


# ---------------------------------------------------------------- facts
def fact_set(key: str, value: str, source: str = "", scope: str = "global") -> dict:
    key = (key or "").strip()
    if not key or len(key) > 200:
        raise MemoryError("invalid_fact", "fact key must be 1-200 characters")
    if len(value) > 10000:
        raise MemoryError("invalid_fact", "fact value is too long (max 10000 chars)")
    clean_scope = _norm_scope(scope)
    if clean_scope == "all":
        raise MemoryError("invalid_scope", "cannot store a fact under scope 'all'")
    now = _now_iso()
    archived_previous = False
    with _connect() as conn:
        prev = conn.execute(
            "SELECT * FROM structured_facts WHERE key = ? AND scope = ?",
            (key, clean_scope),
        ).fetchone()
        if prev is not None and (prev["value"] != value or prev["source"] != source):
            conn.execute(
                "INSERT INTO fact_history (history_id, key, value, source, valid_from, invalidated_at, superseded_by, scope)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:12], key, prev["value"], prev["source"], prev["updated_at"], now, value, clean_scope),
            )
            archived_previous = True
        conn.execute(
            "INSERT INTO structured_facts (key, value, source, updated_at, scope)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(key, scope) DO UPDATE SET value=excluded.value,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (key, value, source, now, clean_scope),
        )
    return {
        "key": key,
        "value": value,
        "source": source,
        "scope": clean_scope,
        "updated_at": now,
        "archived_previous": archived_previous,
    }


def fact_history(key: str, scope: str = "global") -> dict:
    """Return current value + chronological superseded history of a structured fact (v9.1)."""
    key = (key or "").strip()
    clean_scope = _norm_scope(scope)
    with _connect() as conn:
        cur = conn.execute(
            "SELECT * FROM structured_facts WHERE key = ? AND scope = ?",
            (key, clean_scope),
        ).fetchone()
        hist = conn.execute(
            "SELECT * FROM fact_history WHERE key = ? AND scope = ? ORDER BY invalidated_at ASC",
            (key, clean_scope),
        ).fetchall()
    return {
        "key": key,
        "scope": clean_scope,
        "current": _fact_row(cur) if cur is not None else None,
        "history": [dict(r) for r in hist],
    }


def fact_get(key: str, scope: str | None = None) -> dict:
    req = _norm_scope(scope)
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM structured_facts WHERE key = ? AND scope = ?",
            (key, req),
        ).fetchone()
        if row is None and req != "global":
            row = conn.execute(
                "SELECT * FROM structured_facts WHERE key = ? AND scope = 'global'",
                (key,),
            ).fetchone()
    if row is None:
        raise MemoryError("fact_not_found", f"no such fact: {key} (scope={req})")
    return _fact_row(row)


def fact_list(scope: str | None = None) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM structured_facts ORDER BY key, scope").fetchall()
    return [_fact_row(r) for r in rows if _scope_allows(r["scope"], scope)]


def fact_delete(key: str, scope: str = "global") -> dict:
    clean_scope = _norm_scope(scope)
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM structured_facts WHERE key = ? AND scope = ?",
            (key, clean_scope),
        )
    if cur.rowcount == 0:
        raise MemoryError("fact_not_found", f"no such fact: {key} (scope={clean_scope})")
    return {"key": key, "scope": clean_scope, "deleted": True}


# ---------------------------------------------------------------- semantic
class SemanticAddArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)
    source_run_ids: list[str] = Field(default_factory=list)
    sensitivity: Literal["low", "medium", "high"] = "low"
    expires_at: str | None = None
    scope: str = Field(default="global", min_length=1, max_length=120)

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
            "  created_at, last_confirmed_at, expires_at, sensitivity, scope)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                memory_id,
                args.statement,
                args.confidence,
                json.dumps(args.source_run_ids, ensure_ascii=False),
                now,
                now,
                args.expires_at,
                args.sensitivity,
                _norm_scope(args.scope),
            ),
        )
        try:
            conn.execute(
                "INSERT INTO semantic_fts (memory_id, tokens) VALUES (?, ?)",
                (memory_id, _index_text(args.statement)),
            )
        except sqlite3.OperationalError:
            pass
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
            "SELECT * FROM semantic_memories ORDER BY confidence DESC, created_at DESC"
        ).fetchall()
    return [_memory_row(r) for r in rows]


def semantic_list(
    include_expired: bool = False,
    include_invalidated: bool = False,
    scope: str | None = None,
) -> list[dict]:
    mems = _all_memories()
    out: list[dict] = []
    for m in mems:
        if not include_invalidated and m.get("invalidated_at"):
            continue
        if not include_expired and _is_expired(m["expires_at"]):
            continue
        if not _scope_allows(m.get("scope"), scope):
            continue
        out.append(m)
    return out


def semantic_supersede(
    old_memory_id: str,
    new_statement: str,
    *,
    confidence: float | None = None,
    source_run_ids: list[str] | None = None,
) -> dict:
    """Invalidate an old semantic memory and link it to a newly created replacement (v9)."""
    old = semantic_get(old_memory_id)
    new_args = SemanticAddArgs(
        statement=new_statement,
        confidence=confidence if confidence is not None else float(old["confidence"]),
        source_run_ids=source_run_ids if source_run_ids is not None else list(old["source_run_ids"]),
        sensitivity=old["sensitivity"],
        scope=old.get("scope", "global"),
    )
    created = semantic_add(new_args)
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            "UPDATE semantic_memories SET invalidated_at = ?, superseded_by = ? WHERE memory_id = ?",
            (now, created["memory_id"], old_memory_id),
        )
        try:
            conn.execute("DELETE FROM semantic_fts WHERE memory_id = ?", (old_memory_id,))
        except sqlite3.OperationalError:
            pass
    return {
        "old_memory_id": old_memory_id,
        "invalidated_at": now,
        "superseded_by": created["memory_id"],
        "new_memory": created,
    }


def semantic_search(query: str, scope: str | None = None) -> list[dict]:
    tokens = _tokenize_search(query)
    if not tokens:
        return semantic_list(include_expired=False, scope=scope)

    fts_q = _fts_query(query)
    if fts_q:
        try:
            with _connect() as conn:
                rows = conn.execute(
                    "SELECT m.*, bm25(semantic_fts) AS rank"
                    " FROM semantic_fts f"
                    " JOIN semantic_memories m ON m.memory_id = f.memory_id"
                    " WHERE semantic_fts MATCH ?"
                    " ORDER BY rank ASC, m.confidence DESC",
                    (fts_q,),
                ).fetchall()
            if rows:
                return [
                    _memory_row(r)
                    for r in rows
                    if not _is_expired(r["expires_at"])
                    and not (r["invalidated_at"] if "invalidated_at" in r.keys() else None)
                    and _scope_allows(r["scope"] if "scope" in r.keys() else "global", scope)
                ]
        except sqlite3.OperationalError:
            pass

    mems = semantic_list(include_expired=False, scope=scope)
    scored: list[tuple[float, float, dict]] = []
    for m in mems:
        s = _match_score(m["statement"], tokens)
        if s > 0:
            scored.append((s, float(m["confidence"]), m))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [item[2] for item in scored]


def semantic_get(memory_id: str) -> dict:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM semantic_memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()
    if row is None:
        raise MemoryError("memory_not_found", f"no such memory: {memory_id}")
    return _memory_row(row)


def semantic_confirm(memory_id: str) -> dict:
    record = semantic_get(memory_id)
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
        cur = conn.execute("DELETE FROM semantic_memories WHERE memory_id = ?", (memory_id,))
        try:
            conn.execute("DELETE FROM semantic_fts WHERE memory_id = ?", (memory_id,))
        except sqlite3.OperationalError:
            pass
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
            "INSERT INTO lessons (lesson_id, domain, mistake, rule, source_run_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (lesson_id, domain, mistake, rule, source_run_id, now),
        )
        try:
            conn.execute(
                "INSERT INTO lessons_fts (lesson_id, tokens) VALUES (?, ?)",
                (lesson_id, _index_text(f"{domain} {mistake} {rule}")),
            )
        except sqlite3.OperationalError:
            pass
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
                "SELECT * FROM lessons WHERE domain = ? ORDER BY created_at DESC", (domain,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM lessons ORDER BY created_at DESC").fetchall()
    return [_lesson_row(r) for r in rows]


def lesson_search(query: str) -> list[dict]:
    tokens = _tokenize_search(query)
    if not tokens:
        return lesson_list()

    fts_q = _fts_query(query)
    if fts_q:
        try:
            with _connect() as conn:
                rows = conn.execute(
                    "SELECT l.*, bm25(lessons_fts) AS rank"
                    " FROM lessons_fts f"
                    " JOIN lessons l ON l.lesson_id = f.lesson_id"
                    " WHERE lessons_fts MATCH ?"
                    " ORDER BY rank ASC, l.created_at DESC",
                    (fts_q,),
                ).fetchall()
            if rows:
                return [_lesson_row(r) for r in rows]
        except sqlite3.OperationalError:
            pass

    scored: list[tuple[float, dict]] = []
    for lesson in lesson_list():
        haystack = f"{lesson['domain']} {lesson['mistake']} {lesson['rule']}"
        s = _match_score(haystack, tokens)
        if s > 0:
            scored.append((s, lesson))
    scored.sort(key=lambda item: -item[0])
    return [item[1] for item in scored]


def lesson_delete(lesson_id: str) -> dict:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM lessons WHERE lesson_id = ?", (lesson_id,))
        try:
            conn.execute("DELETE FROM lessons_fts WHERE lesson_id = ?", (lesson_id,))
        except sqlite3.OperationalError:
            pass
    if cur.rowcount == 0:
        raise MemoryError("lesson_not_found", f"no such lesson: {lesson_id}")
    return {"lesson_id": lesson_id, "deleted": True}


# ---------------------------------------------------------------- consolidation (v8)
def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def consolidate_memories(*, dry_run: bool = True, similarity_threshold: float = 0.78) -> dict:
    """Prune expired semantic memories and merge near-duplicate memories/lessons."""
    all_mems = _all_memories()
    expired_ids = [m["memory_id"] for m in all_mems if _is_expired(m["expires_at"])]
    active_mems = [m for m in all_mems if not _is_expired(m["expires_at"])]

    kept: list[tuple[dict, set[str]]] = []
    merge_ops: list[dict] = []

    for m in active_mems:
        toks = set(_tokenize_search(m["statement"]))
        merged_into: dict | None = None
        for km, ktoks in kept:
            if m["statement"].strip().lower() == km["statement"].strip().lower() or _jaccard(toks, ktoks) >= similarity_threshold:
                merged_into = km
                break
        if merged_into is not None:
            combined_runs = list(dict.fromkeys([*merged_into["source_run_ids"], *m["source_run_ids"]]))
            merged_into["source_run_ids"] = combined_runs
            merged_into["confidence"] = max(float(merged_into["confidence"]), float(m["confidence"]))
            merge_ops.append({
                "dropped_id": m["memory_id"],
                "kept_id": merged_into["memory_id"],
                "dropped_statement": m["statement"][:100],
            })
        else:
            kept.append((dict(m), toks))

    # Deduplicate exact/near-duplicate lessons in same domain
    all_lessons = lesson_list()
    kept_lessons: list[tuple[dict, set[str]]] = []
    dup_lesson_ids: list[str] = []
    for les in all_lessons:
        ltoks = set(_tokenize_search(f"{les['mistake']} {les['rule']}"))
        is_dup = any(
            kl["domain"] == les["domain"] and _jaccard(ltoks, kltoks) >= similarity_threshold
            for kl, kltoks in kept_lessons
        )
        if is_dup:
            dup_lesson_ids.append(les["lesson_id"])
        else:
            kept_lessons.append((les, ltoks))

    if not dry_run:
        with _connect() as conn:
            for mid in expired_ids:
                conn.execute("DELETE FROM semantic_memories WHERE memory_id = ?", (mid,))
                try:
                    conn.execute("DELETE FROM semantic_fts WHERE memory_id = ?", (mid,))
                except sqlite3.OperationalError:
                    pass
            for op in merge_ops:
                conn.execute("DELETE FROM semantic_memories WHERE memory_id = ?", (op["dropped_id"],))
                try:
                    conn.execute("DELETE FROM semantic_fts WHERE memory_id = ?", (op["dropped_id"],))
                except sqlite3.OperationalError:
                    pass
            for km, _ in kept:
                conn.execute(
                    "UPDATE semantic_memories SET confidence = ?, source_run_ids = ? WHERE memory_id = ?",
                    (km["confidence"], json.dumps(km["source_run_ids"], ensure_ascii=False), km["memory_id"]),
                )
            for lid in dup_lesson_ids:
                conn.execute("DELETE FROM lessons WHERE lesson_id = ?", (lid,))
                try:
                    conn.execute("DELETE FROM lessons_fts WHERE lesson_id = ?", (lid,))
                except sqlite3.OperationalError:
                    pass

    return {
        "dry_run": dry_run,
        "expired_semantic_count": len(expired_ids),
        "merged_semantic_count": len(merge_ops),
        "deduped_lesson_count": len(dup_lesson_ids),
        "merge_details": merge_ops[:20],
    }


# ---------------------------------------------------------------- skill usage telemetry
def _skill_usage_row(row: sqlite3.Row) -> dict:
    return {
        "skill_name": row["skill_name"],
        "load_count": int(row["load_count"]),
        "promote_count": int(row["promote_count"]),
        "useful_count": int(row["useful_count"]),
        "mismatch_count": int(row["mismatch_count"]),
        "last_used_at": row["last_used_at"],
        "last_note": row["last_note"],
    }


def record_skill_event(
    skill_name: str,
    event: Literal["load", "promote", "useful", "mismatch"],
    note: str = "",
) -> dict:
    name = (skill_name or "").strip().lower()
    if not name or len(name) > 200:
        raise MemoryError("invalid_skill_usage", "skill_name must be 1-200 characters")
    col_map = {
        "load": "load_count",
        "promote": "promote_count",
        "useful": "useful_count",
        "mismatch": "mismatch_count",
    }
    if event not in col_map:
        raise MemoryError("invalid_skill_usage", f"unknown skill event: {event}")
    col = col_map[event]
    now = _now_iso()
    clean_note = (note or "").strip()[:500]
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO skill_usage (skill_name, {col}, last_used_at, last_note)"
            " VALUES (?, 1, ?, ?)"
            f" ON CONFLICT(skill_name) DO UPDATE SET {col} = {col} + 1,"
            " last_used_at = excluded.last_used_at,"
            " last_note = CASE WHEN excluded.last_note != '' THEN excluded.last_note ELSE skill_usage.last_note END",
            (name, now, clean_note),
        )
        row = conn.execute("SELECT * FROM skill_usage WHERE skill_name = ?", (name,)).fetchone()
    return _skill_usage_row(row)


def get_skill_usage_map() -> dict[str, dict]:
    try:
        with _connect() as conn:
            rows = conn.execute("SELECT * FROM skill_usage").fetchall()
        return {r["skill_name"]: _skill_usage_row(r) for r in rows}
    except Exception:
        return {}


# ---------------------------------------------------------------- context
def build_context(query: str | None = None, limit: int = 5, scope: str | None = None) -> dict:
    if limit < 1:
        raise MemoryError("invalid_context", "limit must be >= 1")
    facts = fact_list(scope=scope)
    lessons = lesson_search(query) if query else lesson_list()
    mems = semantic_search(query, scope=scope) if query else semantic_list(include_expired=False, scope=scope)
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
    lines = ["# Session context (agent-phase1 memory)"]
    if facts_in:
        lines.append("## Exact facts")
        for f in facts_in:
            lines.append(f"- {f['key']}: {f['value']} (source: {f['source']})")
    if lessons_in:
        lines.append("## Lessons learned (avoid these mistakes)")
        for lesson in lessons_in:
            lines.append(f"- [{lesson['domain']}] {lesson['rule']}（踩过的坑：{lesson['mistake']}）")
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
    # v10.5 read-only host memory bridge: surface existing ~/MEMORY.md etc.
    # excerpts without ever writing to them (package shipped the bridge
    # module + `memory bridge` CLI but did not wire it into context).
    bridge: dict = {"count": 0, "files": [], "bridge_text": ""}
    try:
        from . import memory_bridge as _mb_mod
        bridge = _mb_mod.read_external_memory_summary()
    except Exception:
        pass
    if bridge.get("bridge_text"):
        lines.append(bridge["bridge_text"])
    return {
        "query": query,
        "limit": limit,
        "scope": _norm_scope(scope),
        "total": len(items),
        "facts": facts_in,
        "lessons": lessons_in,
        "semantic_memories": mems_in,
        "items": items,
        "external_memory_bridge": {"count": bridge.get("count", 0),
                                   "files": [f["name"] for f in bridge.get("files", [])]},
        "context_text": "\n".join(lines),
    }


_PROJECT_STYLE_LEAK_RE = re.compile(
    r"(小机器人|无人声|不要人声|无字幕|不要字幕|动画故事版|口播版|仅限本条|这次改为|上一版太静|这版改成|单项目)",
    re.IGNORECASE,
)


def check_memory_md(path: Path | None = None) -> dict:
    """Scan ~/MEMORY.md for single-project style preferences that leaked into global Preferences (v9.1)."""
    target = Path(path).expanduser() if path else (Path.home() / "MEMORY.md")
    if not target.is_file():
        return {"path": str(target), "exists": False, "flagged": [], "count": 0}
    lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
    in_project_only = False
    flagged: list[dict] = []
    for idx, line in enumerate(lines, 1):
        low = line.strip().lower()
        if line.startswith("#"):
            in_project_only = ("单项目" in line) or ("project-only" in low)
            continue
        if in_project_only:
            continue
        m = _PROJECT_STYLE_LEAK_RE.search(line)
        if m:
            flagged.append({
                "line": idx,
                "matched": m.group(0),
                "preview": line.strip()[:160],
                "suggestion": "疑似单项目风格偏好混入全局 MEMORY.md，建议移至「单项目临时偏好」或改存 memory.db --scope project:<slug>",
            })
    return {
        "path": str(target),
        "exists": True,
        "count": len(flagged),
        "flagged": flagged,
    }
