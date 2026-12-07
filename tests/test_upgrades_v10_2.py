"""v10.2 tests: Precision Domain Classifier & Auto-Router (multi-signal + negation + fs grounding)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        cwd=str(PROJECT_ROOT),
        env=dict(os.environ),
        capture_output=True,
        text=True,
    )


def test_v10_2_precision_domain_classification_across_domains():
    cases = [
        ("做一个基于 Three.js + PBR + HDRI 的 3D 材质工作台", "web_3d", "diamond", True),
        ("批量出 4 条 AI 榜单口播视频，带人声配音和字幕条", "video_media", "fanout", False),
        ("重构 Python CLI 工作流引擎并补齐 pytest 单元测试", "backend_cli", "diamond", False),
        ("写一份带竞品对比的 2026 AI Agent 行业深度研报", "content_research", "stage-gate", False),
        ("用 pandas + duckdb 清洗 CSV 销售数据并生成统计图表", "data_analytics", "stage-gate", False),
    ]
    for task, expected_dom, expected_dag, expected_see in cases:
        p = run_cli("domain", "classify", task)
        assert p.returncode == 0, p.stderr
        obj = json.loads(p.stdout)
        assert obj["primary_domain"] == expected_dom, f"task={task} got={obj}"
        assert obj["recommended_dag_kind"] == expected_dag
        assert obj["needs_visual_see"] is expected_see
        assert obj["confidence"] >= 0.5


def test_v10_2_negation_prevents_false_domain_routing():
    """Explicit negation ('不要做视频') must not misclassify a Python CLI task as video_media."""
    p = run_cli("domain", "classify", "做一个 Python CLI 数据清洗脚本，不要做视频，不要做网页")
    assert p.returncode == 0
    obj = json.loads(p.stdout)
    assert obj["primary_domain"] != "video_media"
    assert obj["primary_domain"] in ("backend_cli", "data_analytics")
    assert len(obj["negated_spans"]) >= 1


def test_v10_2_filesystem_grounding_resolves_vague_prompt(tmp_path: Path):
    """When user prompt is vague ('帮我优化这个项目'), inspecting project_dir identifies the true domain."""
    proj = tmp_path / "three_app"
    proj.mkdir()
    (proj / "package.json").write_text(
        json.dumps({"dependencies": {"three": "^0.170.0", "react": "^19.0.0"}}),
        encoding="utf-8",
    )
    p = run_cli("domain", "classify", "帮我优化这个项目", "--project-dir", str(proj))
    assert p.returncode == 0
    obj = json.loads(p.stdout)
    assert obj["primary_domain"] == "web_3d"
    assert any("fs:package.json" in e for e in obj["evidence"])


def test_v10_2_pipeline_auto_routes_by_detected_domain(tmp_path: Path):
    """pipeline init automatically classifies domain and wires domain-specific verifier flags."""
    proj = tmp_path / "vid_batch"
    proj.mkdir()
    p = run_cli(
        "pipeline", "init",
        "--task", "批量剪辑 4 条口播视频并配字幕",
        "--project-dir", str(proj),
        "--direction", "口播配音 + 动效图表，保留人声",
    )
    assert p.returncode == 0, p.stderr
    obj = json.loads(p.stdout)
    assert obj["domain_profile"]["primary_domain"] == "video_media"
    assert "--media" in obj["domain_profile"]["recommended_verifier_flags"]
    assert "remotion" in obj["next_command"] or "video" in obj["next_command"]
