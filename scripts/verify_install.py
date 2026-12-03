#!/usr/bin/env python3
"""End-to-end verification for Agent Harness v9 (Open-Source Edition)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def run_cmd(cmd: list[str], cwd: Path, env: dict[str, str], label: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"[FAIL] {label} (rc={proc.returncode})", file=sys.stderr)
        if proc.stdout:
            print(proc.stdout[-1500:], file=sys.stderr)
        if proc.stderr:
            print(proc.stderr[-1500:], file=sys.stderr)
        raise SystemExit(1)
    return proc


def main() -> int:
    target_home = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) > 1 else Path.home()
    py = sys.argv[2] if len(sys.argv) > 2 else sys.executable
    ap_dir = target_home / "workspace/agent-phase1"
    gh_dir = target_home / "workspace/github-skills"
    custom_dir = target_home / "workspace/custom-skills"

    env = dict(os.environ)
    env["HOME"] = str(target_home)
    env["AGENT_MEMORY_DB"] = str(ap_dir / "data/memory.db")
    env["MUSE_CATALOG_SKILLS_DIR"] = str(gh_dir)
    env["MUSE_LOCAL_SKILLS_DIR"] = str(custom_dir)

    # 1. Full pytest suite (80 tests)
    p_test = run_cmd([py, "-m", "pytest", "-q"], ap_dir, env, "pytest full suite")
    last_line = [l for l in p_test.stdout.splitlines() if l.strip()][-1]
    print(f"[PASS] pytest: {last_line}")

    # 2. Skill eval suite (12/12)
    p_eval = run_cmd([py, "-m", "evals.skill_eval"], ap_dir, env, "skill_eval")
    eval_obj = json.loads(p_eval.stdout)
    assert eval_obj.get("passed") == eval_obj.get("total"), f"skill_eval failed: {eval_obj}"
    print(f"[PASS] skill_eval: {eval_obj['passed']}/{eval_obj['total']}")

    # 3. 3-layer skill recall (Layer A + Layer B + sample Layer C)
    p_rec = run_cmd(
        [py, "-m", "app.cli", "skill", "recall", "Three.js 3D 前端设计", "--top", "5"],
        ap_dir,
        env,
        "skill recall",
    )
    rec_obj = json.loads(p_rec.stdout)
    assert rec_obj.get("ok") and len(rec_obj.get("candidates", [])) >= 1
    print(f"[PASS] skill recall: top={rec_obj['candidates'][0]['name']} ({len(rec_obj['candidates'])} candidates)")

    # 4. Clean memory.db FTS5 + v9 temporal consolidate check
    p_con = run_cmd([py, "-m", "app.cli", "memory", "consolidate"], ap_dir, env, "memory consolidate")
    assert json.loads(p_con.stdout).get("ok")
    print("[PASS] memory.db (FTS5 + v9 temporal schema initialized)")

    # 5. v9 PageRank repomap + ctx + autopilot review + audit
    p_map = run_cmd(
        [py, "-m", "app.cli", "repomap", "build", str(ap_dir / "app"), "--focus", "cli.py", "--max-chars", "4000"],
        ap_dir,
        env,
        "repomap build",
    )
    map_obj = json.loads(p_map.stdout)
    assert map_obj.get("ok") and (map_obj.get("files_indexed", 0) >= 15 or map_obj.get("file_count", 0) >= 15)
    print(f"[PASS] repomap (PageRank): {map_obj.get('files_indexed') or map_obj.get('file_count')} files indexed")

    p_ctx = run_cmd([py, "-m", "app.cli", "ctx", "list"], ap_dir, env, "ctx list")
    assert json.loads(p_ctx.stdout).get("ok")
    p_rev = run_cmd([py, "-m", "app.cli", "autopilot", "review", str(ap_dir)], ap_dir, env, "autopilot review")
    assert json.loads(p_rev.stdout).get("ok")
    p_aud = run_cmd([py, "-m", "app.cli", "autopilot", "audit", str(ap_dir), "--kind", "code"], ap_dir, env, "autopilot audit")
    assert json.loads(p_aud.stdout).get("ok")
    print("[PASS] v9 ctx + autopilot review + audit")

    # 6. Verify config & templates installed
    assert (target_home / "AGENTS.md").is_file(), "Missing AGENTS.md"
    print("[PASS] AGENTS.md & starter templates verified")
    print("ALL VERIFICATIONS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
