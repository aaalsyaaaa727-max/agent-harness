"""Context-Aware Structured Patch Tool & Shadow Git Snapshots (v9).

Inspired by:
- OpenAI Codex CLI (`apply_patch`): strict context-matched hunk edits that
  reject missing or ambiguous hunks instead of corrupting large files, plus
  silent pre-edit backup for instant rollback.
- Google Gemini CLI (Shadow Git checkpointing): maintains an isolated shadow
  Git repository under `logs/shadow_git/<hash>/` targeting `--work-tree <dir>`
  so per-step diffs and instant restores NEVER pollute the user's real `.git`.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import logs_mgmt


class PatchError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _backup_file(path: Path, run_id: str | None) -> str | None:
    if not path.is_file():
        return None
    bdir = logs_mgmt.get_logs_dir() / "backups" / (run_id or "patch-adhoc")
    bdir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]
    dst = bdir / f"{path.name}.{digest}.bak"
    shutil.copy2(path, dst)
    return str(dst)


def parse_codex_patch(patch_text: str) -> list[dict]:
    """Parse Codex-style `*** Update File: <path>` / `@@` hunks into structured edits."""
    edits: list[dict] = []
    cur_file: str | None = None
    cur_hunks: list[dict] = []
    before_lines: list[str] | None = None
    after_lines: list[str] | None = None

    def _flush_hunk() -> None:
        nonlocal before_lines, after_lines
        if before_lines is not None and after_lines is not None:
            if before_lines or after_lines:
                cur_hunks.append({
                    "before": "\n".join(before_lines),
                    "after": "\n".join(after_lines),
                })
        before_lines = None
        after_lines = None

    def _flush_file() -> None:
        nonlocal cur_file, cur_hunks
        _flush_hunk()
        if cur_file and cur_hunks:
            edits.append({"path": cur_file, "hunks": cur_hunks})
        cur_file = None
        cur_hunks = []

    for raw in patch_text.splitlines():
        if raw.startswith("*** Begin Patch") or raw.startswith("*** End Patch"):
            continue
        if raw.startswith("*** Update File:"):
            _flush_file()
            cur_file = raw.split(":", 1)[1].strip()
            continue
        if raw.startswith("@@"):
            _flush_hunk()
            before_lines = []
            after_lines = []
            continue
        if before_lines is None or after_lines is None:
            continue
        if raw.startswith("-"):
            before_lines.append(raw[1:])
        elif raw.startswith("+"):
            after_lines.append(raw[1:])
        elif raw.startswith(" "):
            before_lines.append(raw[1:])
            after_lines.append(raw[1:])
        else:
            before_lines.append(raw)
            after_lines.append(raw)

    _flush_file()
    if not edits:
        raise PatchError("empty_patch", "no valid '*** Update File:' hunks found in patch")
    return edits


def apply_structured_patch(
    path: str,
    hunks: list[dict],
    *,
    run_id: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Apply context-verified hunks to a single file; abort atomically on any mismatch/ambiguity."""
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise PatchError("file_not_found", f"target file not found: {target}")
    if not hunks:
        raise PatchError("empty_hunks", "at least one hunk is required")

    original = target.read_text(encoding="utf-8")
    updated = original

    for idx, h in enumerate(hunks):
        before = str(h.get("before", ""))
        after = str(h.get("after", ""))
        if not before:
            raise PatchError("invalid_hunk", f"hunk #{idx + 1} has empty 'before' context")
        count = updated.count(before)
        if count == 0:
            raise PatchError(
                "hunk_not_found",
                f"hunk #{idx + 1} context not found in {target.name}",
            )
        if count > 1:
            raise PatchError(
                "hunk_ambiguous",
                f"hunk #{idx + 1} matched {count} places in {target.name}; include more surrounding context lines",
            )
        updated = updated.replace(before, after, 1)

    backup_path: str | None = None
    if not dry_run:
        backup_path = _backup_file(target, run_id)
        _atomic_write_text(target, updated)

    return {
        "path": str(target),
        "hunks_applied": len(hunks),
        "dry_run": dry_run,
        "backup_path": backup_path,
        "chars_before": len(original),
        "chars_after": len(updated),
    }


def apply_codex_patch(
    patch_text: str,
    *,
    base_dir: str | None = None,
    run_id: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Parse and validate ALL files in a Codex-style patch before writing any of them."""
    edits = parse_codex_patch(patch_text)
    root = Path(base_dir).expanduser().resolve() if base_dir else Path.cwd()

    # Phase 1: dry-run validate every file so partial failure never leaves half-patched files
    for e in edits:
        fp = Path(e["path"])
        full = fp if fp.is_absolute() else (root / fp)
        apply_structured_patch(str(full), e["hunks"], run_id=run_id, dry_run=True)

    results: list[dict] = []
    for e in edits:
        fp = Path(e["path"])
        full = fp if fp.is_absolute() else (root / fp)
        results.append(apply_structured_patch(str(full), e["hunks"], run_id=run_id, dry_run=dry_run))

    return {
        "files_patched": len(results),
        "dry_run": dry_run,
        "results": results,
    }


# ---------------------------------------------------------------- Shadow Git Checkpointing
_SHADOW_EXCLUDES = """.git
.venv
venv
node_modules
__pycache__
.pytest_cache
dist
build
logs
*.pyc
"""


def _shadow_dir_for(project_dir: Path) -> Path:
    digest = hashlib.sha1(str(project_dir).encode("utf-8")).hexdigest()[:12]
    return logs_mgmt.get_logs_dir() / "shadow_git" / f"{project_dir.name}-{digest}"


def _run_shadow_git(shadow_dir: Path, project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    cmd = ["git", f"--git-dir={shadow_dir}", f"--work-tree={project_dir}", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


def _ensure_shadow_repo(project_dir: Path) -> Path:
    shadow_dir = _shadow_dir_for(project_dir)
    if not (shadow_dir / "HEAD").is_file():
        shadow_dir.mkdir(parents=True, exist_ok=True)
        init = subprocess.run(["git", "init", "--bare", str(shadow_dir)], capture_output=True, text=True, timeout=15)
        if init.returncode != 0:
            raise PatchError("shadow_init_failed", init.stderr.strip())
        _run_shadow_git(shadow_dir, project_dir, "config", "user.email", "muse-shadow@local")
        _run_shadow_git(shadow_dir, project_dir, "config", "user.name", "Muse Shadow")
        exclude = shadow_dir / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(_SHADOW_EXCLUDES, encoding="utf-8")
    return shadow_dir


def shadow_snapshot(project_dir: str, *, message: str = "snapshot") -> dict:
    """Capture an isolated Shadow Git snapshot without touching the project's real .git."""
    root = Path(project_dir).expanduser().resolve()
    if not root.is_dir():
        raise PatchError("dir_not_found", f"project directory not found: {root}")
    shadow_dir = _ensure_shadow_repo(root)

    add = _run_shadow_git(shadow_dir, root, "add", "-A")
    if add.returncode != 0:
        raise PatchError("shadow_add_failed", add.stderr.strip())

    # Check if there are changes vs HEAD
    status = _run_shadow_git(shadow_dir, root, "status", "--porcelain")
    if not status.stdout.strip():
        head = _run_shadow_git(shadow_dir, root, "rev-parse", "--short", "HEAD")
        return {
            "project_dir": str(root),
            "shadow_dir": str(shadow_dir),
            "created": False,
            "commit": head.stdout.strip() if head.returncode == 0 else None,
            "note": "working tree unchanged since last snapshot",
        }

    commit = _run_shadow_git(shadow_dir, root, "commit", "-m", (message or "snapshot")[:200])
    if commit.returncode != 0:
        raise PatchError("shadow_commit_failed", (commit.stderr or commit.stdout).strip())
    rev = _run_shadow_git(shadow_dir, root, "rev-parse", "--short", "HEAD").stdout.strip()
    return {
        "project_dir": str(root),
        "shadow_dir": str(shadow_dir),
        "created": True,
        "commit": rev,
        "message": message[:200],
    }


def shadow_log(project_dir: str, *, limit: int = 10) -> dict:
    root = Path(project_dir).expanduser().resolve()
    shadow_dir = _shadow_dir_for(root)
    if not (shadow_dir / "HEAD").is_file():
        return {"project_dir": str(root), "snapshots": []}
    proc = _run_shadow_git(
        shadow_dir, root, "log", f"-n{max(1, limit)}", "--format=%h|%cI|%s"
    )
    items: list[dict] = []
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3:
                items.append({"commit": parts[0], "timestamp": parts[1], "message": parts[2]})
    return {"project_dir": str(root), "snapshots": items}


def shadow_diff(project_dir: str, *, ref: str = "HEAD") -> dict:
    root = Path(project_dir).expanduser().resolve()
    shadow_dir = _shadow_dir_for(root)
    if not (shadow_dir / "HEAD").is_file():
        raise PatchError("shadow_missing", f"no shadow snapshots exist for {root}")
    proc = _run_shadow_git(shadow_dir, root, "diff", ref)
    if proc.returncode != 0:
        raise PatchError("shadow_diff_failed", proc.stderr.strip())
    return {
        "project_dir": str(root),
        "ref": ref,
        "diff": proc.stdout[:12000],
        "truncated": len(proc.stdout) > 12000,
    }


def shadow_restore(project_dir: str, *, ref: str = "HEAD") -> dict:
    root = Path(project_dir).expanduser().resolve()
    shadow_dir = _shadow_dir_for(root)
    if not (shadow_dir / "HEAD").is_file():
        raise PatchError("shadow_missing", f"no shadow snapshots exist for {root}")
    proc = _run_shadow_git(shadow_dir, root, "checkout", ref, "--", ".")
    if proc.returncode != 0:
        raise PatchError("shadow_restore_failed", proc.stderr.strip())
    return {"project_dir": str(root), "restored_to": ref, "ok": True}
