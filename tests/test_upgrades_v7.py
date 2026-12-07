"""v7 Bio-Inspired Autonomous Kernel tests (orchestrator, repomap, refine, reflect)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import autopilot, orchestrator as orch, refine, reflect, repomap, skills as skills_mod  # noqa: E402


def test_01_orchestrator_cyclic_graph_stall_replan_and_rewind(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    run_id = "orchtest01"

    init = orch.init_orchestrator(run_id, {
        "goal": "Build 3D PBR Workbench",
        "facts": ["Use React + TypeScript + Three.js"],
        "shared_contracts": ["src/types/scene.ts"],
        "nodes": [
            {"id": "n0", "role": "coordinator", "title": "Define shared types", "owned_paths": ["src/types"]},
            {"id": "n1", "role": "executor", "title": "3D Scene", "depends_on": ["n0"], "owned_paths": ["src/scene"]},
            {"id": "n2", "role": "executor", "title": "Storage", "depends_on": ["n0"], "owned_paths": ["src/storage"]},
            {"id": "n3", "role": "reviewer", "title": "Integrate & Review", "depends_on": ["n1", "n2"], "owned_paths": ["src/App.tsx"]},
        ],
    })
    assert init["ready_nodes"] == ["n0"]

    # Dispatch n0 and finish it -> unlocks n1 & n2 in parallel
    d0 = orch.dispatch_ready(run_id)
    assert d0["dispatched_count"] == 1 and d0["dispatches"][0]["node_id"] == "n0"
    artifact = tmp_path / "scene.ts"
    artifact.write_text("export type Scene = {};\n", encoding="utf-8")
    s1 = orch.record_step(run_id, {
        "node_id": "n0", "node_status": "done", "agent_id": "agent-n0",
        "artifacts": [str(artifact)], "making_progress": True,
        "next_speaker": "executor", "instruction": "fan out n1 and n2",
    })
    assert set(s1["ready_nodes"]) == {"n1", "n2"}
    assert s1["stall_count"] == 0

    # Fan-out n1 and n2 simultaneously (LangGraph Send style)
    d_par = orch.dispatch_ready(run_id)
    assert d_par["dispatched_count"] == 2

    # Simulate 2 stalled progress checks (Magentic-One Progress Ledger)
    st1 = orch.record_step(run_id, {"making_progress": False, "is_looping": True, "next_speaker": "executor", "instruction": "retry"})
    assert st1["stall_count"] == 1 and st1["replan_required"] is False
    st2 = orch.record_step(run_id, {"making_progress": False, "is_looping": True, "next_speaker": "coordinator", "instruction": "stuck"})
    assert st2["stall_count"] == 2 and st2["replan_required"] is True and st2["reset_context_recommended"] is True

    # Outer-loop replan: inject dynamic fix node and reset stall
    added = orch.add_dynamic_node(
        run_id,
        {"id": "n_fix", "role": "executor", "title": "Alternative shader approach", "depends_on": ["n0"], "owned_paths": ["src/shaders"]},
        replan_facts=["Switch to lightweight procedural PMREM"],
    )
    assert added["added_node"] == "n_fix"
    assert added["ledger_revision"] == 2

    # LangGraph Time-Travel rewind back to superstep 1 (right after n0 done)
    rw = orch.rewind_superstep(run_id, 1)
    assert rw["rewound_to"] == 1
    assert set(rw["ready_nodes"]) == {"n1", "n2"}


def test_02_orchestrator_rejects_cycles_and_ownership_conflicts(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    with pytest.raises(orch.OrchestratorError) as exc:
        orch.init_orchestrator("cyc01", {
            "goal": "Bad cycle",
            "nodes": [
                {"id": "a", "role": "executor", "title": "A", "depends_on": ["b"]},
                {"id": "b", "role": "executor", "title": "B", "depends_on": ["a"]},
            ],
        })
    assert exc.value.code == "dependency_cycle"

    orch.init_orchestrator("conf01", {
        "goal": "Ownership conflict",
        "nodes": [
            {"id": "a", "role": "executor", "title": "A", "owned_paths": ["src/shared"]},
            {"id": "b", "role": "executor", "title": "B", "owned_paths": ["src/shared"]},
        ],
    })
    with pytest.raises(orch.OrchestratorError) as exc2:
        orch.dispatch_ready("conf01")
    assert exc2.value.code == "ownership_conflict"


def test_03_dynamic_repomap_extracts_python_and_ts_symbols(tmp_path: Path):
    proj = tmp_path / "demo_proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "engine.py").write_text(
        "class SceneEngine:\n    def render(self): pass\n    def _private(self): pass\n\ndef load_glb(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "App.tsx").write_text(
        "export interface SceneConfig { exposure: number }\nexport function App() { return null }\n",
        encoding="utf-8",
    )
    res = repomap.build_repomap(str(proj))
    assert res["file_count"] == 2
    assert "class SceneEngine(render)" in res["map_text"]
    assert "def load_glb()" in res["map_text"]
    assert "SceneConfig" in res["map_text"]
    assert "App" in res["map_text"]


def test_04_refine_best_of_n_prevents_regression(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    refine.record_candidate("ref01", label="v1-draft", score=78.0, tests_passed=True, artifact="dist/v1")
    refine.record_candidate("ref01", label="v2-polished", score=94.5, tests_passed=True, artifact="dist/v2")
    refine.record_candidate("ref01", label="v3-broken-refactor", score=98.0, tests_passed=False, artifact="dist/v3")

    best = refine.best_candidate("ref01")
    # Passing tests strictly outrank failing tests even if score is lower
    assert best["best"]["label"] == "v2-polished"
    assert best["best"]["score"] == 94.5


def test_05_reflect_and_auto_synthesize_skill(tmp_path: Path, monkeypatch):
    local_skills = tmp_path / "custom-skills"
    local_skills.mkdir()
    monkeypatch.setenv("AGENT_CUSTOM_SKILLS_DIR", str(local_skills))
    monkeypatch.setenv("AGENT_SKILL_INDEX_CACHE", str(tmp_path / "idx.json"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "mem.db"))

    pack = autopilot.autopilot_start("做一个 3D PBR 材质预览工作台")
    run_id = pack["run_id"]
    autopilot.save_blueprint(run_id, {
        "deep_intent": "构建浏览器端 3D 材质工作台",
        "tech_stack_and_architecture": "React + TypeScript + Vite + Three.js + IndexedDB",
        "github_deep_refs": ["donmccurdy/three-gltf-viewer: 拖放导入与自动居中取景"],
        "anti_slop_rules": ["离线打包 Draco WASM", "GPU 资源完整 dispose"],
        "self_prompt": "以一线设计工具标准构建完整多文件 3D 工程，确保离线可用、PBR 实时调节、IndexedDB 持久化与零控制台报错。",
    })

    ref = reflect.reflect_run(run_id)
    assert ref["has_blueprint"] is True
    assert ref["trace_events"] >= 2

    synth = reflect.synthesize_skill(
        "threejs-pbr-workbench",
        trigger="构建离线可用 3D GLB/PBR 材质预览工作台时使用。",
        run_id=run_id,
        custom_dir=local_skills,
    )
    assert synth["name"] == "threejs-pbr-workbench"
    loaded = skills_mod.load_skill("threejs-pbr-workbench", custom_dir=local_skills)
    assert "IndexedDB" in loaded["content"]
    assert "donmccurdy/three-gltf-viewer" in loaded["content"]
