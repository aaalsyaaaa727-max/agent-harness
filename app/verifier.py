"""Deterministic Binary Verification Engine & Stop Hook (v10).

Inspired by:
- promptfoo/promptfoo: deterministic observable PASS/FAIL assertions (no vague 0-100 self-grades)
- OpenHands Verification Stack: Stop Hook returning rc=2 to block premature completion
- Aider Verification Loop: test/lint check + regression detection against best snapshot

Zero external dependencies (Python standard library only).
"""
from __future__ import annotations

import json
import py_compile
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = PROJECT_ROOT / "logs"
from .state import logs_dir

_PLACEHOLDER_RE = re.compile(
    r"\b(TODO|FIXME|TBD|NotImplementedError)\b|占位符|待补充|待实现",
    re.IGNORECASE,
)
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".muse-shadow", "logs"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iter_project_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.is_file():
            out.append(p)
    return out


def _check_media_files(root: Path, files: list[Path], locked_dir_text: str | None) -> dict:
    """Verify video/media deliverables with ffprobe when present (honestly UNVERIFIED if ffprobe missing)."""
    media_exts = {".mp4", ".mov", ".mkv", ".webm"}
    media_files = [f for f in files if f.suffix.lower() in media_exts]
    if not media_files:
        return {"id": "media_integrity", "status": "UNVERIFIED", "evidence": "No video files found in target."}
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {
            "id": "media_integrity",
            "status": "UNVERIFIED",
            "evidence": f"Found {len(media_files)} video file(s) but ffprobe is not installed.",
        }
    need_audio = bool(
        locked_dir_text
        and any(k in locked_dir_text for k in ("人声", "配音", "口播", "音轨", "voiceover", "audio"))
        and not any(k in locked_dir_text for k in ("无人声", "不要人声", "无声"))
    )
    problems: list[str] = []
    checked = 0
    for mf in media_files:
        checked += 1
        if mf.stat().st_size == 0:
            problems.append(f"{mf.name}: 0 bytes")
            continue
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(mf)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if proc.returncode != 0:
                problems.append(f"{mf.name}: ffprobe failed")
                continue
            info = json.loads(proc.stdout or "{}")
            streams = [s.get("codec_type") for s in info.get("streams", [])]
            dur = float((info.get("format") or {}).get("duration") or 0.0)
            if "video" not in streams or dur <= 0:
                problems.append(f"{mf.name}: invalid video stream or duration={dur}")
            if need_audio and "audio" not in streams:
                problems.append(f"{mf.name}: missing audio stream required by .muse-direction.md")
        except Exception as exc:
            problems.append(f"{mf.name}: {exc}")
    return {
        "id": "media_integrity",
        "status": "PASS" if not problems else "FAIL",
        "evidence": f"Verified {checked} video file(s) cleanly (need_audio={need_audio})."
        if not problems
        else "; ".join(problems[:5]),
    }


def verify_project(
    target_dir: str | Path,
    *,
    test_cmd: str | None = None,
    required_files: list[str] | None = None,
    run_id: str | None = None,
    require_tests: bool = False,
    check_media: bool = False,
    timeout: int = 120,
) -> dict:
    """Run deterministic binary checks. Never assigns a subjective 0-100 score."""
    root = Path(target_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Target directory not found: {root}")

    checks: list[dict] = []
    files = _iter_project_files(root)

    if required_files:
        missing = [rel for rel in required_files if not (root / rel).is_file()]
        empty = [rel for rel in required_files if (root / rel).is_file() and (root / rel).stat().st_size == 0]
        checks.append({
            "id": "required_files",
            "status": "PASS" if (not missing and not empty) else "FAIL",
            "evidence": f"All {len(required_files)} required files exist and are non-empty."
            if (not missing and not empty)
            else f"missing={missing}, empty={empty}",
        })
    else:
        checks.append({
            "id": "project_non_empty",
            "status": "PASS" if files else "FAIL",
            "evidence": f"{len(files)} project files found.",
        })

    syntax_errors: list[str] = []
    py_count = 0
    json_count = 0
    for f in files:
        if f.suffix == ".py":
            py_count += 1
            try:
                py_compile.compile(str(f), doraise=True)
            except py_compile.PyCompileError as exc:
                syntax_errors.append(f"{f.relative_to(root)}: {exc.msg}")
        elif f.suffix == ".json":
            json_count += 1
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except Exception as exc:
                syntax_errors.append(f"{f.relative_to(root)}: {exc}")

    if py_count + json_count == 0:
        checks.append({
            "id": "syntax_and_json",
            "status": "UNVERIFIED",
            "evidence": "No .py or .json files found to syntax-check.",
        })
    elif not syntax_errors:
        checks.append({
            "id": "syntax_and_json",
            "status": "PASS",
            "evidence": f"Compiled {py_count} .py and parsed {json_count} .json files cleanly.",
        })
    else:
        checks.append({
            "id": "syntax_and_json",
            "status": "FAIL",
            "evidence": "; ".join(syntax_errors[:8]),
        })

    placeholder_hits: list[str] = []
    for f in files:
        if f.suffix not in (".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sh"):
            continue
        rel_str = str(f.relative_to(root))
        if "test" in f.parts or f.name.startswith("test_"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for idx, line in enumerate(text.splitlines(), 1):
            if "placeholder_" in line and "re.compile" in line:
                continue
            if "_PLACEHOLDER_RE" in line or "placeholder / TODO" in line or line.strip().startswith('r"\\b(TODO'):
                continue
            if _PLACEHOLDER_RE.search(line):
                placeholder_hits.append(f"{rel_str}:L{idx}: {line.strip()[:80]}")
                if len(placeholder_hits) >= 10:
                    break
        if len(placeholder_hits) >= 10:
            break

    checks.append({
        "id": "no_placeholders",
        "status": "PASS" if not placeholder_hits else "FAIL",
        "evidence": "0 placeholders/TODOs in source files." if not placeholder_hits else "; ".join(placeholder_hits[:5]),
    })

    effective_cmd = test_cmd
    if not effective_cmd and (root / "tests").is_dir():
        effective_cmd = f"{sys.executable} -m pytest -q"

    if effective_cmd:
        try:
            proc = subprocess.run(
                shlex.split(effective_cmd),
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-4:]
            checks.append({
                "id": "test_execution",
                "status": "PASS" if proc.returncode == 0 else "FAIL",
                "evidence": f"cmd={effective_cmd!r}, rc={proc.returncode}, tail={' | '.join(tail)}",
            })
        except Exception as exc:
            checks.append({
                "id": "test_execution",
                "status": "FAIL",
                "evidence": f"cmd={effective_cmd!r} failed to execute: {exc}",
            })
    else:
        checks.append({
            "id": "test_execution",
            "status": "FAIL" if require_tests else "UNVERIFIED",
            "evidence": "No test command provided and no tests/ directory found (honestly marked UNVERIFIED).",
        })

    lock_md = root / ".muse-direction.md"
    locked_dir_preview = lock_md.read_text(encoding="utf-8", errors="ignore").strip()[:400] if lock_md.is_file() else None
    if check_media:
        checks.append(_check_media_files(root, files, locked_dir_preview))

    passed = sum(1 for c in checks if c["status"] == "PASS")
    failed = sum(1 for c in checks if c["status"] == "FAIL")
    unverified = sum(1 for c in checks if c["status"] == "UNVERIFIED")
    stop_denied = failed > 0
    verdict = "FAIL" if failed > 0 else ("PASS_WITH_UNVERIFIED" if unverified > 0 else "PASS")

    regressed = False
    best_passed = passed
    if run_id:
        logs_dir().mkdir(parents=True, exist_ok=True)
        hist_path = logs_dir() / f"verifier_{run_id}.json"
        history = []
        if hist_path.is_file():
            try:
                history = json.loads(hist_path.read_text(encoding="utf-8"))
            except Exception:
                history = []
        if history:
            prev_best = max(int(h.get("passed", 0)) for h in history)
            best_passed = max(prev_best, passed)
            if passed < prev_best:
                regressed = True
        history.append({
            "ts": _now_iso(),
            "verdict": verdict,
            "passed": passed,
            "failed": failed,
            "unverified": unverified,
        })
        hist_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "target": str(root),
        "verdict": verdict,
        "stop_denied": stop_denied,
        "passed": passed,
        "failed": failed,
        "unverified": unverified,
        "regressed": regressed,
        "best_passed": best_passed,
        "checks": checks,
        "locked_direction_contract": locked_dir_preview,
        "recommendation": (
            "REGRESS_DETECTED: run `shadow restore` to revert to the highest-passing snapshot before retrying."
            if regressed
            else (
                "STOP_DENIED: fix all FAIL checks before delivering."
                if stop_denied
                else "ALL_HARD_CHECKS_PASSED: ready for independent review and delivery."
            )
        ),
    }


def checkpoint_verify(
    target_dir: str | Path,
    *,
    run_id: str,
    test_cmd: str | None = None,
    required_files: list[str] | None = None,
    require_tests: bool = False,
    check_media: bool = False,
    auto_restore: bool = True,
) -> dict:
    """Atomic Auto-Fix Loop step (P0): verify -> snapshot on best -> auto shadow-restore on regression."""
    from . import patch_tool as patch_mod

    res = verify_project(
        target_dir,
        test_cmd=test_cmd,
        required_files=required_files,
        run_id=run_id,
        require_tests=require_tests,
        check_media=check_media,
    )
    action = "none"
    snapshot_ref = None
    best_ref_file = logs_dir() / f"verifier_best_ref_{run_id}.txt"

    if not res["stop_denied"] and not res["regressed"]:
        try:
            snap = patch_mod.shadow_snapshot(target_dir, message=f"best-pass-{res['passed']}-{run_id}")
            snapshot_ref = snap.get("commit") or snap.get("ref") or "HEAD"
            logs_dir().mkdir(parents=True, exist_ok=True)
            best_ref_file.write_text(str(snapshot_ref), encoding="utf-8")
            action = "snapshot_saved"
        except Exception as exc:
            action = f"snapshot_skipped:{exc}"
    elif res["regressed"] and auto_restore and best_ref_file.is_file():
        best_ref = best_ref_file.read_text(encoding="utf-8").strip() or "HEAD"
        try:
            patch_mod.shadow_restore(target_dir, ref=best_ref)
            action = f"auto_restored:{best_ref}"
        except Exception as exc:
            action = f"restore_failed:{exc}"

    return {**res, "checkpoint_action": action, "best_snapshot_ref": snapshot_ref}
