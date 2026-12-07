"""Local Multilingual Vector Index for Hybrid Skill Retrieval (v10.5 — numpy speedup).

Backends (auto-selected in priority order):
1. `fastembed` (ONNX `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`,
   fast local CPU cross-lingual ZH<->EN; note fastembed does not support
   `intfloat/multilingual-e5-small`, verified 2026-12-03 against fastembed 0.9.1)
2. `sentence_transformers` (`intfloat/multilingual-e5-small`)
3. `builtin_ngram` (zero-dependency pure-Python hashed char/subword TF cosine vector fallback)

Incremental SQLite storage (`logs/skill_vectors.db`, override via `AGENT_SKILL_VECTORS_DB`):
only embeds new or modified skills based on SHA-256 text fingerprint.

Speed (v10.5, merged with local fixes): numpy matrix multiply (`M @ q`) with
in-memory cache when numpy is present; without numpy, `candidate_names`
pre-filter restricts the pure-Python scan to BM25 candidates.
"""
from __future__ import annotations

import array
import hashlib
import math
import os
import re
import sqlite3
import struct
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VEC_DB = PROJECT_ROOT / "logs" / "skill_vectors.db"

_EMBEDDER_CACHE: dict[str, object] = {}
_MATRIX_CACHE: dict[tuple, tuple[list[tuple[str, str]], object]] = {}
_BUILTIN_DIM = 256
_TOKEN_RE = re.compile(r"[a-z0-9_\-]+|[一-鿿]", re.IGNORECASE)

try:
    import numpy as _np  # type: ignore
except Exception:
    _np = None


def get_vec_db_path() -> Path:
    env = os.environ.get("AGENT_SKILL_VECTORS_DB", "").strip()
    return Path(env).expanduser() if env else DEFAULT_VEC_DB


def detect_backend(preferred: str = "auto") -> str:
    if preferred in ("fastembed", "sentence_transformers", "builtin_ngram"):
        return preferred
    env_backend = os.environ.get("AGENT_VECTOR_BACKEND", "").strip()
    if env_backend in ("fastembed", "sentence_transformers", "builtin_ngram"):
        return env_backend
    try:
        import fastembed  # noqa: F401
        return "fastembed"
    except Exception:
        pass
    try:
        import sentence_transformers  # noqa: F401
        return "sentence_transformers"
    except Exception:
        pass
    return "builtin_ngram"


def _builtin_embed(texts: list[str]) -> list[list[float]]:
    """Zero-dependency hashed char-ngram + word subword normalized cosine vector."""
    out: list[list[float]] = []
    for raw in texts:
        vec = [0.0] * _BUILTIN_DIM
        low = (raw or "").lower()
        tokens = _TOKEN_RE.findall(low)
        grams: list[str] = []
        for t in tokens:
            grams.append(t)
            if len(t) >= 4 and t.isascii():
                for i in range(len(t) - 2):
                    grams.append(t[i : i + 3])
        # Chinese bigrams for phrase fidelity
        zh = [t for t in tokens if not t.isascii()]
        for i in range(len(zh) - 1):
            grams.append(zh[i] + zh[i + 1])
        for g in grams:
            h = int(hashlib.md5(g.encode("utf-8")).hexdigest()[:8], 16)
            vec[h % _BUILTIN_DIM] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        out.append([v / norm for v in vec])
    return out


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def embed_texts(texts: list[str], *, backend: str = "auto", is_query: bool = False) -> tuple[str, list[list[float]]]:
    b = detect_backend(backend)
    if not texts:
        return b, []
    if b == "fastembed":
        try:
            model = _EMBEDDER_CACHE.get("fastembed")
            model_name = os.environ.get(
                "MUSE_EMBED_MODEL",
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            )
            if model is None:
                from fastembed import TextEmbedding
                # Persistent cache under logs/ (fastembed defaults to /tmp,
                # which vanishes on VM replacement and forces a re-download).
                cache_dir = os.environ.get("MUSE_EMBED_CACHE", "").strip() or str(
                    PROJECT_ROOT / "logs" / "fastembed_cache"
                )
                model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
                _EMBEDDER_CACHE["fastembed"] = model
            # query:/passage: prefixes are an e5 convention; other models
            # (e.g. paraphrase-multilingual-MiniLM) take raw text.
            prefix = ("query: " if is_query else "passage: ") if "e5" in model_name.lower() else ""
            # fastembed vectors are NOT unit-normalized; _dot assumes cosine.
            vecs = [_normalize(list(map(float, v))) for v in model.embed([prefix + t for t in texts])]
            return "fastembed", vecs
        except Exception as exc:
            print(f"warning: fastembed unavailable ({exc}); falling back to builtin_ngram", file=sys.stderr)
            b = "builtin_ngram"
    if b == "sentence_transformers":
        try:
            model = _EMBEDDER_CACHE.get("sentence_transformers")
            model_name = os.environ.get("MUSE_EMBED_MODEL", "intfloat/multilingual-e5-small")
            if model is None:
                from sentence_transformers import SentenceTransformer
                model = SentenceTransformer(model_name)
                _EMBEDDER_CACHE["sentence_transformers"] = model
            prefix = ("query: " if is_query else "passage: ") if "e5" in model_name.lower() else ""
            vecs = [list(map(float, v)) for v in model.encode([prefix + t for t in texts], normalize_embeddings=True)]
            return "sentence_transformers", vecs
        except Exception as exc:
            print(f"warning: sentence_transformers unavailable ({exc}); falling back to builtin_ngram", file=sys.stderr)
            b = "builtin_ngram"
    return "builtin_ngram", _builtin_embed(texts)


def _pack_vec(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vec(blob: bytes, dim: int) -> tuple[float, ...]:
    return struct.unpack(f"<{dim}f", blob)


def _dot(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    return sum(x * y for x, y in zip(a, b))


_VEC_TABLE_SQL = """CREATE TABLE skill_vectors (
    skill_key TEXT NOT NULL,
    name TEXT NOT NULL,
    layer TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    backend TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector_blob BLOB NOT NULL,
    PRIMARY KEY (skill_key, backend)
)"""


def _init_vec_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='skill_vectors'"
    ).fetchone()
    if row is None:
        conn.execute(_VEC_TABLE_SQL)
        conn.commit()
    elif "PRIMARY KEY (skill_key, backend)" not in (row[0] or ""):
        # Migrate pre-2026-12-03 schema (skill_key alone was the PK, so a
        # second backend overwrote the first backend's rows) to the
        # composite key, preserving existing vectors.
        conn.execute("ALTER TABLE skill_vectors RENAME TO skill_vectors_old")
        conn.execute(_VEC_TABLE_SQL)
        conn.execute(
            "INSERT OR REPLACE INTO skill_vectors"
            " (skill_key, name, layer, text_hash, backend, dim, vector_blob)"
            " SELECT skill_key, name, layer, text_hash, backend, dim, vector_blob"
            " FROM skill_vectors_old"
        )
        conn.execute("DROP TABLE skill_vectors_old")
        conn.commit()
    return conn


def _skill_text(c: dict) -> str:
    fields = c.get("_fields") or {}
    parts = [
        c.get("name") or "",
        c.get("category") or "",
        c.get("func") or "",
        fields.get("usage_zh") or c.get("usage") or "",
        fields.get("description_en") or fields.get("description") or "",
        fields.get("keywords") or "",
    ]
    return " | ".join(p.strip() for p in parts if p and p.strip())[:600]


def index_skill_pool(
    pool: list[dict],
    *,
    backend: str = "auto",
    force: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Incrementally index all skills in pool into SQLite vector cache."""
    target = db_path or get_vec_db_path()
    chosen_backend = detect_backend(backend)
    conn = _init_vec_db(target)
    try:
        existing: dict[tuple[str, str], str] = {}
        if not force:
            for row in conn.execute("SELECT skill_key, text_hash, backend FROM skill_vectors").fetchall():
                existing[(row[0], row[2])] = row[1]

        to_embed: list[tuple[str, str, str, str, str]] = []
        skipped = 0
        seen_keys: set[str] = set()
        for c in pool:
            skey = f"{c['layer']}::{c['name'].lower()}"
            if skey in seen_keys:
                continue
            seen_keys.add(skey)
            text = _skill_text(c)
            thash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
            if not force and existing.get((skey, chosen_backend)) == thash:
                skipped += 1
                continue
            to_embed.append((skey, c["name"], c["layer"], thash, text))

        indexed = 0
        actual_backend = chosen_backend
        batch_size = 128
        for i in range(0, len(to_embed), batch_size):
            batch = to_embed[i : i + batch_size]
            actual_backend, vecs = embed_texts([b[4] for b in batch], backend=chosen_backend, is_query=False)
            for (skey, name, layer, thash, _), vec in zip(batch, vecs):
                conn.execute(
                    "INSERT OR REPLACE INTO skill_vectors (skill_key, name, layer, text_hash, backend, dim, vector_blob)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (skey, name, layer, thash, actual_backend, len(vec), _pack_vec(vec)),
                )
                indexed += 1
            # Commit per batch: embedding is slow, holding one write
            # transaction across all batches locks out concurrent readers
            # and loses all progress on failure.
            conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM skill_vectors").fetchone()[0]
    finally:
        conn.close()

    _MATRIX_CACHE.clear()
    return {
        "db_path": str(target),
        "backend": actual_backend,
        "indexed": indexed,
        "skipped": skipped,
        "total": total,
    }


def vector_search_skills(
    query: str,
    pool: list[dict] | None = None,
    *,
    top: int = 25,
    backend: str = "auto",
    db_path: Path | None = None,
    candidate_names: set[str] | None = None,
) -> dict:
    """Cosine search: numpy M@q fast path, else candidate-filtered scan.

    Auto-indexes pool if vector DB is empty for the chosen backend.
    """
    target = db_path or get_vec_db_path()
    chosen = detect_backend(backend)
    conn = _init_vec_db(target)
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM skill_vectors WHERE backend = ?", (chosen,)).fetchone()[0]
    finally:
        conn.close()

    if cnt == 0 and pool:
        index_skill_pool(pool, backend=chosen, db_path=target)

    actual_b, qvecs = embed_texts([query], backend=chosen, is_query=True)
    if not qvecs:
        return {"backend": actual_b, "hits": []}
    qvec = qvecs[0]

    qdim = len(qvec)
    scored: list[tuple[float, str, str]] = []

    if _np is not None:
        # Fast path 1: vectorized matrix multiply over all rows (v10.5).
        # Cache key includes WAL sidecar stat: in WAL mode fresh writes may
        # live in `-wal` while the main file mtime/size stay unchanged.
        def _stat_key(path: Path) -> tuple[int, int]:
            try:
                st = path.stat()
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return (0, 0)

        ckey = (str(target), actual_b, qdim, _stat_key(target),
                _stat_key(Path(str(target) + "-wal")))
        cached = _MATRIX_CACHE.get(ckey)
        if cached is None:
            conn = _init_vec_db(target)
            try:
                rows = conn.execute(
                    "SELECT name, layer, vector_blob FROM skill_vectors"
                    " WHERE backend = ? AND dim = ?",
                    (actual_b, qdim),
                ).fetchall()
            finally:
                conn.close()
            if rows:
                meta = [(r[0], r[1]) for r in rows]
                mat = _np.frombuffer(b"".join(r[2] for r in rows),
                                     dtype=_np.float32).reshape(len(rows), qdim)
                _MATRIX_CACHE.clear()
                _MATRIX_CACHE[ckey] = (meta, mat)
                cached = (meta, mat)
        if cached is not None:
            meta, mat = cached
            sims = mat @ _np.asarray(qvec, dtype=_np.float32)
            k = min(len(sims), max(top * 3, 60))
            if k > 0:
                idx = _np.argpartition(-sims, k - 1)[:k]
                for i in idx:
                    s = float(sims[i])
                    if s > 0.05:
                        scored.append((s, meta[i][0], meta[i][1]))
    else:
        # Fast path 2 (no numpy): restrict scan to candidate_names if given.
        conn = _init_vec_db(target)
        try:
            rows = conn.execute(
                "SELECT name, layer, vector_blob FROM skill_vectors"
                " WHERE backend = ? AND dim = ?",
                (actual_b, qdim),
            ).fetchall()
        finally:
            conn.close()
        lower_filter = {c.lower() for c in candidate_names} if candidate_names else None
        for name, layer, blob in rows:
            if lower_filter is not None and name.lower() not in lower_filter:
                continue
            arr = array.array("f")
            arr.frombytes(blob)
            sim = sum(x * y for x, y in zip(qvec, arr))
            if sim > 0.05:
                scored.append((sim, name, layer))

    scored.sort(key=lambda x: (-x[0], x[1]))
    # Deduplicate by lowercase name keeping highest similarity
    hits: list[dict] = []
    seen: set[str] = set()
    for sim, name, layer in scored:
        nl = name.lower()
        if nl in seen:
            continue
        seen.add(nl)
        hits.append({"name": name, "layer": layer, "similarity": round(float(sim), 4)})
        if len(hits) >= top:
            break
    return {"backend": actual_b, "hits": hits}
