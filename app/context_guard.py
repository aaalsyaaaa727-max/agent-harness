"""Context Guard — Large Tool Output FTS5 Offloading (v9).

Inspired by Continuous-Claude-v3 / Claude Code context-mode:
- Keeps massive build logs, test traces, or web dumps out of Muse's active
  context window by automatically storing outputs exceeding `max_inline_chars`
  (default 4000) into a local SQLite FTS5 store (`logs/context_blobs.db`).
- Returns a compact summary (head + tail + auto-detected error lines + `blob_id`)
  so Muse can surgically query exact lines with `ctx search` / `ctx get`.
- Zero external dependencies (pure Python stdlib `sqlite3`).
"""
from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import logs_mgmt

_ERROR_LINE_RE = re.compile(
    r"(?:error|exception|traceback|failed|fatal|assert|panic|syntaxerror|typeerror|enoent|报错|失败)",
    re.IGNORECASE,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS blobs (
    blob_id TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    total_chars INTEGER NOT NULL,
    total_lines INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blob_chunks (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    blob_id TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    content TEXT NOT NULL
);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS blob_chunks_fts USING fts5(
    chunk_id UNINDEXED,
    blob_id UNINDEXED,
    content
);
"""


def get_blobs_db_path() -> Path:
    return logs_mgmt.get_logs_dir() / "context_blobs.db"


def _connect() -> sqlite3.Connection:
    db_path = get_blobs_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.executescript(_SCHEMA)
    try:
        conn.executescript(_FTS_SCHEMA)
    except sqlite3.OperationalError:
        pass
    conn.row_factory = sqlite3.Row
    return conn


def _chunk_lines(text: str, chunk_chars: int = 1200) -> list[tuple[int, int, str]]:
    lines = text.splitlines()
    if not lines:
        return [(1, 1, "")]
    chunks: list[tuple[int, int, str]] = []
    buf: list[str] = []
    buf_len = 0
    start_line = 1
    for idx, line in enumerate(lines, start=1):
        buf.append(line)
        buf_len += len(line) + 1
        if buf_len >= chunk_chars:
            chunks.append((start_line, idx, "\n".join(buf)))
            buf = []
            buf_len = 0
            start_line = idx + 1
    if buf:
        chunks.append((start_line, len(lines), "\n".join(buf)))
    return chunks


def offload_output(
    text: str,
    *,
    source: str = "",
    run_id: str = "",
    max_inline_chars: int = 4000,
) -> dict:
    """Return text inline if small, or offload to SQLite FTS5 and return a compact digest."""
    raw = text or ""
    if len(raw) <= max_inline_chars:
        return {
            "offloaded": False,
            "total_chars": len(raw),
            "total_lines": len(raw.splitlines()),
            "text": raw,
        }

    blob_id = f"blob-{uuid.uuid4().hex[:10]}"
    lines = raw.splitlines()
    chunks = _chunk_lines(raw)
    now = datetime.now(timezone.utc).isoformat()

    with _connect() as conn:
        conn.execute(
            "INSERT INTO blobs (blob_id, source, run_id, total_chars, total_lines, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (blob_id, source[:200], run_id[:100], len(raw), len(lines), now),
        )
        for s_line, e_line, content in chunks:
            cur = conn.execute(
                "INSERT INTO blob_chunks (blob_id, start_line, end_line, content) VALUES (?, ?, ?, ?)",
                (blob_id, s_line, e_line, content),
            )
            cid = cur.lastrowid
            try:
                conn.execute(
                    "INSERT INTO blob_chunks_fts (chunk_id, blob_id, content) VALUES (?, ?, ?)",
                    (cid, blob_id, content),
                )
            except sqlite3.OperationalError:
                pass

    error_lines = [
        f"L{idx}: {ln[:220]}"
        for idx, ln in enumerate(lines, start=1)
        if _ERROR_LINE_RE.search(ln)
    ][:12]

    head = "\n".join(lines[:15])[:1200]
    tail = "\n".join(lines[-20:])[-1500:]
    return {
        "offloaded": True,
        "blob_id": blob_id,
        "source": source,
        "total_chars": len(raw),
        "total_lines": len(lines),
        "chunks": len(chunks),
        "error_lines": error_lines,
        "head_preview": head,
        "tail_preview": tail,
        "query_hint": f"ctx search {blob_id} \"<关键词>\" 或 ctx get {blob_id} --start-line 1 --end-line 80",
    }


def search_blob(blob_id: str, query: str, *, limit: int = 5) -> dict:
    q = (query or "").strip()
    if not q:
        raise ValueError("query must not be empty")
    terms = [t.replace('"', "") for t in re.split(r"\s+", q) if t.replace('"', "")]
    fts_q = " OR ".join(f'"{t}"' for t in terms[:8])

    hits: list[dict] = []
    with _connect() as conn:
        try:
            rows = conn.execute(
                "SELECT c.start_line, c.end_line, c.content, bm25(blob_chunks_fts) AS rank"
                " FROM blob_chunks_fts f"
                " JOIN blob_chunks c ON c.chunk_id = f.chunk_id"
                " WHERE f.blob_id = ? AND blob_chunks_fts MATCH ?"
                " ORDER BY rank ASC LIMIT ?",
                (blob_id, fts_q, max(1, limit)),
            ).fetchall()
            for r in rows:
                hits.append({
                    "start_line": r["start_line"],
                    "end_line": r["end_line"],
                    "snippet": r["content"][:1000],
                })
        except sqlite3.OperationalError:
            pass

        if not hits:
            rows = conn.execute(
                "SELECT start_line, end_line, content FROM blob_chunks WHERE blob_id = ?",
                (blob_id,),
            ).fetchall()
            q_low = q.lower()
            for r in rows:
                if q_low in r["content"].lower() or any(t.lower() in r["content"].lower() for t in terms):
                    hits.append({
                        "start_line": r["start_line"],
                        "end_line": r["end_line"],
                        "snippet": r["content"][:1000],
                    })
                    if len(hits) >= limit:
                        break

    return {"blob_id": blob_id, "query": q, "hit_count": len(hits), "hits": hits}


def get_blob_lines(blob_id: str, *, start_line: int = 1, end_line: int = 80) -> dict:
    s = max(1, int(start_line))
    e = max(s, int(end_line))
    with _connect() as conn:
        meta = conn.execute("SELECT * FROM blobs WHERE blob_id = ?", (blob_id,)).fetchone()
        if meta is None:
            raise FileNotFoundError(f"blob not found: {blob_id}")
        rows = conn.execute(
            "SELECT start_line, end_line, content FROM blob_chunks"
            " WHERE blob_id = ? AND end_line >= ? AND start_line <= ?"
            " ORDER BY start_line ASC",
            (blob_id, s, e),
        ).fetchall()

    sliced: list[str] = []
    for r in rows:
        chunk_start = int(r["start_line"])
        for offset, ln in enumerate(r["content"].splitlines()):
            line_no = chunk_start + offset
            if s <= line_no <= e:
                sliced.append(f"{line_no}: {ln}")

    return {
        "blob_id": blob_id,
        "start_line": s,
        "end_line": e,
        "total_lines": int(meta["total_lines"]),
        "text": "\n".join(sliced),
    }


def list_blobs(*, limit: int = 20) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM blobs ORDER BY created_at DESC LIMIT ?",
            (max(1, limit),),
        ).fetchall()
    return [dict(r) for r in rows]
