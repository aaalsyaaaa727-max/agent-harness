"""v10 tests: Deterministic Verifier Stop Hook, GitHub Benchmark Digest, 5-Stage Pipeline."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args: str, env_override: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def test_v10_verifier_stop_hook_catches_defects_and_passes_clean(tmp_path: Path):
    proj = tmp_path / "demo_proj"
    proj.mkdir()
    marker = "TO" + "DO"
    (proj / "app.py").write_text(f"def add(a, b):\n    # {marker}: fix me\n    return a - b\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests/test_app.py").write_text("from app import add\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")

    p_fail = run_cli("verifier", "gate", str(proj), "--run", "v10-stop-test")
    assert p_fail.returncode == 2
    obj = json.loads(p_fail.stdout)
    assert obj["stop_denied"] is True
    assert obj["verdict"] == "FAIL"
    assert obj["failed"] >= 2

    (proj / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    p_ok = run_cli("verifier", "gate", str(proj), "--run", "v10-stop-test")
    assert p_ok.returncode == 0, p_ok.stdout
    ok_obj = json.loads(p_ok.stdout)
    assert ok_obj["stop_denied"] is False
    assert ok_obj["verdict"] == "PASS"
    assert ok_obj["regressed"] is False

    (proj / "app.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    p_reg = run_cli("verifier", "gate", str(proj), "--run", "v10-stop-test")
    assert p_reg.returncode == 2
    reg_obj = json.loads(p_reg.stdout)
    assert reg_obj["regressed"] is True
    assert "shadow restore" in reg_obj["recommendation"]


def test_v10_verifier_honest_unverified_when_no_tests(tmp_path: Path):
    proj = tmp_path / "no_tests_proj"
    proj.mkdir()
    (proj / "main.py").write_text("x = 1\n", encoding="utf-8")

    p = run_cli("verifier", "gate", str(proj))
    assert p.returncode == 0
    obj = json.loads(p.stdout)
    assert obj["verdict"] == "PASS_WITH_UNVERIFIED"
    test_chk = next(c for c in obj["checks"] if c["id"] == "test_execution")
    assert test_chk["status"] == "UNVERIFIED"

    p_strict = run_cli("verifier", "gate", str(proj), "--require-tests")
    assert p_strict.returncode == 2


def test_v10_github_benchmark_digest_formatter():
    sys.path.insert(0, str(PROJECT_ROOT))
    from app import github_skills as gh

    sample = [
        {
            "full_name": "promptfoo/promptfoo",
            "stars": 18000,
            "language": "TypeScript",
            "html_url": "https://github.com/promptfoo/promptfoo",
            "description": "Test your prompts, agents, and RAGs",
            "top_tree": ["src/", "package.json", "README.md"],
            "sub_trees": {"src": ["assertions/", "evaluator.ts"]},
            "manifests": {"package.json": '{"name":"promptfoo"}'},
            "readme_excerpt": "Deterministic assertions + LLM rubric evals.",
        },
        {
            "full_name": "yamadashy/repomix",
            "stars": 21000,
            "language": "TypeScript",
            "html_url": "https://github.com/yamadashy/repomix",
            "description": "Pack your repository into an AI-friendly file",
            "top_tree": ["src/", "package.json"],
            "sub_trees": {"src": ["core/"]},
            "manifests": {"package.json": '{"name":"repomix"}'},
            "readme_excerpt": "Token counting + remote repo compression.",
        },
    ]
    out = gh.format_benchmark_digest(sample, max_chars_per_repo=2000)
    assert out["repo_count"] == 2
    assert "promptfoo/promptfoo" in out["matrix_markdown"]
    assert "yamadashy/repomix" in out["digest_markdown"]


def test_v10_pipeline_enforces_verify_before_deliver(tmp_path: Path):
    proj = tmp_path / "pipe_proj"
    proj.mkdir()
    (proj / "main.py").write_text("def ok():\n    return True\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests/test_main.py").write_text("from main import ok\ndef test_ok():\n    assert ok()\n", encoding="utf-8")

    p_init = run_cli(
        "pipeline", "init",
        "--task", "Build CLI tool",
        "--project-dir", str(proj),
        "--direction", "Pure Python CLI with pytest",
    )
    assert p_init.returncode == 0, p_init.stderr
    obj = json.loads(p_init.stdout)
    rid = obj["run_id"]
    assert obj["stages"]["direction_lock"]["status"] == "done"
    assert (proj / ".muse-direction.md").is_file()

    p_skip = run_cli("pipeline", "advance", rid, "--stage", "deliver")
    assert p_skip.returncode != 0
    assert json.loads(p_skip.stdout)["error"] == "stage_order_blocked"

    assert run_cli("pipeline", "advance", rid, "--stage", "benchmark", "--artifact", str(proj / "main.py")).returncode == 0
    assert run_cli("pipeline", "advance", rid, "--stage", "build", "--artifact", str(proj / "main.py")).returncode == 0
    p_ver = run_cli("pipeline", "advance", rid, "--stage", "verify", "--run-verify")
    assert p_ver.returncode == 0, p_ver.stdout + p_ver.stderr
    p_del = run_cli("pipeline", "advance", rid, "--stage", "deliver")
    assert p_del.returncode == 0
    assert json.loads(p_del.stdout)["progress"] == "5/5"
