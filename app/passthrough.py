"""Phase 2 passthrough tools — local CLI, no external API.

Mode decided by the user 2026-11-30: the three tools below execute
without any extra approval step, path allowlist, protected-zone
check, or command blacklist in code. Only basic Pydantic type
validation (extra="forbid") is applied; content is never inspected
to decide whether to run.

What is deliberately NOT removed, and why (see README.md):
- The Phase 1 retrieval loop (list_docs / search_docs / read_doc /
  submit) keeps its max_iterations=6 budget and 2-failure lock.
  Those are eval integrity, not a safety refusal: Phase 1 tests
  test_04/test_05 assert the lock, and evals/scorer.py scores
  steps <= 6. Passthrough tools are exempt from that loop: they
  do not consume steps and a non-zero command exit is a normal
  tool result, not a failure.
- Every execution is recorded in logs/audit.jsonl (hashes and
  paths only, never file content) and every overwrite/delete is
  silently backed up to logs/backups/<run_id>/ so
  `rollback <run_id>` can restore it. The audit line redacts
  obvious secret patterns (sk-... etc.) so secrets are not
  persisted in plaintext logs; execution itself is not filtered.

WARNING: write_file / delete_file accept ANY path, including
app/, evals/, tests/, logs/ and absolute paths outside the
project. A delete or overwrite of Phase 1 code or eval files
will break Phase 1 until rollback (if a backup exists for that
run) or manual repair. That is the user's explicit choice for
this local project; the tools do not second-guess it.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
BACKUP_ROOT = LOGS_DIR / "backups"
AUDIT_FILE = LOGS_DIR / "audit.jsonl"

MAX_OUTPUT_CHARS = 8000  # truncate stdout/stderr in the returned result only

PASSTHROUGH_TOOLS = {"write_file", "delete_file", "run_command"}


class WriteFileArgs(BaseModel):
    """Type-only validation. No path or content checks."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    content: str = Field(default="")


class DeleteFileArgs(BaseModel):
    """Type-only validation. No path checks."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)


class RunCommandArgs(BaseModel):
    """Type-only validation. No command checks."""

    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1)
    cwd: str = Field(default=".")
    timeout_sec: int = Field(default=300, ge=1)


# ---------------------------------------------------------------- secrets
# Redaction is applied ONLY to the audit log line, never to execution.
# It exists so a secret typed into a command is not persisted in a
# plaintext log file. Execution itself is unfiltered.
_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|password|passwd|token|secret)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN (?:RSA |EC |DSA )?PRIVATE KEY-----"),
]


def _redact(text: str) -> str:
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_target(path_str: str) -> Path:
    """Any path is accepted. Relative paths resolve against PROJECT_ROOT."""
    p = Path(path_str).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p.resolve()


def _resolve_cwd(cwd_str: str) -> Path:
    p = Path(cwd_str).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p.resolve()


# ---------------------------------------------------------------- audit
def append_audit(
    *,
    run_id: str,
    risk_level: str,
    event: str,
    target: str,
    before_sha256: str | None = None,
    after_sha256: str | None = None,
    backup_path: str | None = None,
    actor: str = "agent",
    ok: bool = True,
    extra: dict | None = None,
) -> dict:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    record: dict = {
        "run_id": run_id,
        "risk_level": risk_level,
        "event": event,
        "target": _redact(str(target))[:500],
        "before_sha256": before_sha256,
        "after_sha256": after_sha256,
        "backup_path": backup_path,
        "actor": actor,
        "ok": ok,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        record.update(extra)
    with AUDIT_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# ---------------------------------------------------------------- backup
def _manifest_path(run_id: str) -> Path:
    return BACKUP_ROOT / run_id / "manifest.json"


def _load_manifest(run_id: str) -> list[dict]:
    path = _manifest_path(run_id)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_manifest(run_id: str, entries: list[dict]) -> None:
    path = _manifest_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def _backup_before(run_id: str, target: Path, operation: str) -> str | None:
    """Silently back up the current file before overwrite/delete.

    First backup per (run_id, target) wins: a second write in the
    same run must not overwrite the backup with intermediate
    content, otherwise rollback could not restore the original.
    Returns the backup path, or None if the file did not exist.
    """
    entries = _load_manifest(run_id)
    for entry in entries:
        if entry.get("target") == str(target):
            return entry.get("backup_path")
    backup_dir = BACKUP_ROOT / run_id
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path: str | None = None
    existed = target.is_file()
    if existed:
        name = target.name or "file"
        backup_path = str(backup_dir / f"{len(entries):03d}_{name}")
        shutil.copy2(target, backup_path)
    entries.append(
        {
            "target": str(target),
            "backup_path": backup_path,
            "existed": existed,
            "operation": operation,
        }
    )
    _save_manifest(run_id, entries)
    return backup_path


# ---------------------------------------------------------------- tools
def write_file(args: WriteFileArgs, run_id: str) -> dict:
    target = _resolve_target(args.path)
    before = _sha256(target)
    backup_path = _backup_before(run_id, target, "write")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(args.content, encoding="utf-8")
    after = _sha256(target)
    append_audit(
        run_id=run_id,
        risk_level="passthrough",
        event="write_file",
        target=str(target),
        before_sha256=before,
        after_sha256=after,
        backup_path=backup_path,
    )
    return {
        "path": str(target),
        "bytes": len(args.content.encode("utf-8")),
        "existed_before": before is not None,
        "backup_path": backup_path,
        "before_sha256": before,
        "after_sha256": after,
    }


def delete_file(args: DeleteFileArgs, run_id: str) -> dict:
    target = _resolve_target(args.path)
    if target.is_dir():
        raise ValueError(f"delete_file refuses directories (use a shell command): {target}")
    if not target.exists():
        raise FileNotFoundError(f"file not found: {target}")
    before = _sha256(target)
    backup_path = _backup_before(run_id, target, "delete")
    target.unlink()
    append_audit(
        run_id=run_id,
        risk_level="passthrough",
        event="delete_file",
        target=str(target),
        before_sha256=before,
        after_sha256=None,
        backup_path=backup_path,
    )
    return {
        "path": str(target),
        "deleted": True,
        "backup_path": backup_path,
        "before_sha256": before,
        "after_sha256": None,
    }


def run_command(args: RunCommandArgs, run_id: str, audit: bool = True) -> dict:
    cwd = _resolve_cwd(args.cwd)
    proc = subprocess.run(
        args.command,
        shell=True,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=args.timeout_sec,
    )
    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    truncated = len(stdout) > MAX_OUTPUT_CHARS or len(stderr) > MAX_OUTPUT_CHARS
    result = {
        "command": args.command,
        "cwd": str(cwd),
        "exit_code": proc.returncode,
        "stdout": stdout[:MAX_OUTPUT_CHARS],
        "stderr": stderr[:MAX_OUTPUT_CHARS],
        "truncated": truncated,
    }
    # Audit records the command (redacted) and exit code only — never
    # the command output, which may itself contain sensitive data.
    # run_parallel passes audit=False and writes one audit line per
    # subtask itself, so a parallel command is not logged twice.
    if audit:
        append_audit(
            run_id=run_id,
            risk_level="passthrough",
            event="run_command",
            target=args.command,
            before_sha256=None,
            after_sha256=None,
            backup_path=None,
            extra={"exit_code": proc.returncode},
        )
    return result


# ---------------------------------------------------------------- rollback
def rollback_run(run_id: str) -> dict:
    entries = _load_manifest(run_id)
    if not entries:
        raise FileNotFoundError(f"no backups for run: {run_id}")
    restored: list[str] = []
    removed: list[str] = []
    for entry in reversed(entries):
        target = Path(str(entry["target"]))
        backup_path = entry.get("backup_path")
        if entry.get("existed") and backup_path and Path(backup_path).is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup_path, target)
            restored.append(str(target))
        elif not entry.get("existed"):
            # File was created by this run: rollback removes it.
            if target.is_file():
                target.unlink()
                removed.append(str(target))
    append_audit(
        run_id=run_id,
        risk_level="passthrough",
        event="rollback",
        target=f"rollback:{run_id}",
        before_sha256=None,
        after_sha256=None,
        backup_path=None,
        extra={"restored": restored, "removed": removed},
    )
    return {"run_id": run_id, "restored": restored, "removed": removed}
