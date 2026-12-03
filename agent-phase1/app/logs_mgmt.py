"""Logs & backups lifecycle governance (v3).

v3 upgrades:
- Respects `AGENT_LOGS_DIR` env var (allowing tests to isolate logs without
  polluting real `logs/`).
- Adds `stale_active_days` option to `logs_prune()`: by default all `active`
  runs remain protected; passing `--stale-active-days 7` (with `--dry-run`
  preview first) safely archives abandoned zombie `active` runs that have not
  been modified for N+ days.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOGS_DIR = PROJECT_ROOT / "logs"


def get_logs_dir(override: Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    raw = os.environ.get("AGENT_LOGS_DIR", "").strip()
    if raw:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else PROJECT_ROOT / p
    return DEFAULT_LOGS_DIR


def _size_and_count(paths: list[Path]) -> dict:
    total_bytes = 0
    count = 0
    for p in paths:
        if p.is_file():
            count += 1
            try:
                total_bytes += p.stat().st_size
            except OSError:
                pass
    return {"files": count, "bytes": total_bytes}


def logs_stats(logs_dir: Path | None = None) -> dict:
    base = get_logs_dir(logs_dir)
    if not base.is_dir():
        return {"logs_dir": str(base), "total_files": 0, "total_bytes": 0, "active_runs": 0, "stale_active_7d": 0, "categories": {}}

    all_files = [p for p in base.rglob("*") if p.is_file()]
    states = list(base.glob("state_*.json"))
    submissions = list(base.glob("submission_*.json"))
    reviews = list(base.glob("review_pack_*.md"))
    backups = [p for p in (base / "backups").rglob("*") if p.is_file()] if (base / "backups").is_dir() else []
    handoffs = [p for p in (base / "handoffs").rglob("*") if p.is_file()] if (base / "handoffs").is_dir() else []
    archive = [p for p in (base / "archive").rglob("*") if p.is_file()] if (base / "archive").is_dir() else []

    active_runs = 0
    stale_active_7d = 0
    cutoff_7d = time.time() - 7 * 86400
    for sp in states:
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            if data.get("status") == "active":
                active_runs += 1
                if sp.stat().st_mtime <= cutoff_7d:
                    stale_active_7d += 1
        except Exception:
            pass

    return {
        "logs_dir": str(base),
        "total_files": len(all_files),
        "total_bytes": sum(p.stat().st_size for p in all_files if p.exists()),
        "active_runs": active_runs,
        "stale_active_7d": stale_active_7d,
        "categories": {
            "states": _size_and_count(states),
            "submissions": _size_and_count(submissions),
            "review_packs": _size_and_count(reviews),
            "backups": _size_and_count(backups),
            "handoffs": _size_and_count(handoffs),
            "archive": _size_and_count(archive),
            "traces_jsonl": _size_and_count([base / "traces.jsonl"]),
            "audit_jsonl": _size_and_count([base / "audit.jsonl"]),
        },
    }


def _protected_run_ids(base: Path, stale_active_days: int | None) -> tuple[set[str], set[str]]:
    """Return (protected_active_ids, stale_active_ids)."""
    protected: set[str] = set()
    stale: set[str] = set()
    stale_cutoff = (time.time() - stale_active_days * 86400) if stale_active_days is not None else None
    for sp in base.glob("state_*.json"):
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            if data.get("status") == "active" and data.get("run_id"):
                rid = str(data["run_id"])
                if stale_cutoff is not None and sp.stat().st_mtime <= stale_cutoff:
                    stale.add(rid)
                else:
                    protected.add(rid)
        except Exception:
            pass
    return protected, stale


def logs_prune(
    keep_days: int = 14,
    *,
    stale_active_days: int | None = None,
    dry_run: bool = True,
    logs_dir: Path | None = None,
) -> dict:
    """Archive completed (and optionally stale-active) run artifacts older than threshold."""
    base = get_logs_dir(logs_dir)
    if keep_days < 0:
        raise ValueError("keep_days must be >= 0")
    if stale_active_days is not None and stale_active_days < 0:
        raise ValueError("stale_active_days must be >= 0")
    if not base.is_dir():
        return {"dry_run": dry_run, "keep_days": keep_days, "candidates": [], "archived_count": 0}

    cutoff = time.time() - keep_days * 86400
    protected, stale_active_ids = _protected_run_ids(base, stale_active_days)
    candidates: list[Path] = []

    def _eligible(p: Path, run_id: str) -> bool:
        if run_id in protected:
            return False
        if run_id in stale_active_ids:
            return True
        try:
            return p.stat().st_mtime <= cutoff
        except OSError:
            return False

    for pattern in ("state_*.json", "submission_*.json", "review_pack_*.md"):
        for p in sorted(base.glob(pattern)):
            run_id = p.stem.split("_", 1)[-1]
            if run_id.startswith("pack_"):
                run_id = run_id[len("pack_"):]
            if _eligible(p, run_id):
                candidates.append(p)

    backups_dir = base / "backups"
    if backups_dir.is_dir():
        for sub in sorted(backups_dir.iterdir()):
            if not sub.is_dir():
                continue
            if _eligible(sub, sub.name):
                candidates.append(sub)

    handoffs_dir = base / "handoffs"
    if handoffs_dir.is_dir():
        for hf in sorted(handoffs_dir.glob("*.json")):
            run_id = hf.stem.split("_", 1)[0]
            if _eligible(hf, run_id):
                candidates.append(hf)

    archived: list[str] = []
    if not dry_run and candidates:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        dest_root = base / "archive" / stamp
        for item in candidates:
            rel = item.relative_to(base)
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if dest.is_dir():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            shutil.move(str(item), str(dest))
            archived.append(str(rel))

    return {
        "dry_run": dry_run,
        "keep_days": keep_days,
        "stale_active_days": stale_active_days,
        "protected_active_runs": len(protected),
        "stale_active_candidates": len(stale_active_ids),
        "candidate_count": len(candidates),
        "candidates": [str(c.relative_to(base)) for c in candidates[:100]],
        "archived_count": len(archived),
    }
