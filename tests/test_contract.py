"""v10.7 execution contract: candidates are not execution; evidence gates delivery."""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from app import autopilot, cli, contract, skills as skills_mod, state as task_state


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("AGENT_FEATURE_USAGE_LOG", str(tmp_path / "usage.jsonl"))
    return tmp_path


def _core():
    return [
        {"name": name, "path": f"skills/{name}/SKILL.md", "content_hash": "abc", "chars": 10}
        for name in autopilot.CORE_SIX_SKILLS
    ]


def _make_contract(run_id="contract-test", *, ambiguous=False, memory_items=None):
    task_state.save_state(task_state.TaskState(run_id=run_id, task="test task", goal="test task"))
    return contract.create_contract(
        run_id=run_id,
        task="build a python cli",
        track="code",
        domain_profile={
            "primary_domain": "backend_cli",
            "ambiguous": ambiguous,
            "needs_visual_see": False,
            "recommended_skill_query": "python cli testing",
            "recommended_verifier_flags": [],
        },
        dimensions=[{
            "id": "01-python-cli",
            "dimension": "架构",
            "github_query": "python cli workflow",
            "status": "discovered",
            "source": "ecosystem",
            "candidates": [{"full_name": "x/y", "stars": 1000}],
        }],
        skill_candidates=[{"name": "ship-code", "layer": "local"}],
        core_skills=_core(),
        delivery_skills_loaded=[],
        memory_items=memory_items or [],
        github_enabled=True,
    )


def _advance_through(run_id, req_id, payload, actor="Muse"):
    order = ["pending", "discovered", "selected", "loaded", "applied", "verified", "feedback"]
    req = next(r for r in contract.load_contract(run_id)["requirements"] if r["id"] == req_id)
    while req["status"] != req["required_status"]:
        nxt = order[order.index(req["status"]) + 1]
        req = contract.advance_requirement(run_id, req_id, nxt, payload, actor=actor)["requirement"]
    return req


def test_contract_gate_lists_missing_and_loaded_is_not_applied(env):
    c = _make_contract()
    gate = contract.gate_status(c)
    assert gate["pass"] is False
    missing = {m["id"] for m in gate["missing"]}
    assert "core_skills" in missing
    assert "skill_selection" in missing
    assert "github:01-python-cli" in missing
    checklist = {item["requirement_id"]: item for item in contract.execution_checklist(c)}
    assert checklist["core_skills"]["status"] == "loaded"
    assert checklist["core_skills"]["done"] is False
    assert checklist["acceptance_see"]["done"] is True
    assert checklist["acceptance_see"]["status"] == "not_applicable"


def test_skill_selection_loads_full_text_then_requires_apply_verify_feedback(env, tmp_path):
    _make_contract()
    result = contract.select_skills("contract-test", {
        "selected": [{
            "name": "ship-code",
            "dimension": "测试",
            "reason": "task requires pytest state-transition coverage",
        }],
        "rejected": [],
    })
    loaded = result["loaded_skills"][0]
    assert loaded["content"]
    assert loaded["content_hash"]
    assert loaded["summary_only"] is False
    req_id = "skill:ship-code"
    with pytest.raises(contract.ContractError, match="cannot skip"):
        contract.advance_requirement("contract-test", req_id, "verified", {"evidence": [{"ref": "x"}]})
    contract.advance_requirement("contract-test", req_id, "applied", {
        "rules": [{
            "rule": "use pytest fixtures",
            "action": "isolate contract state in tmp_path",
            "target": "tests/test_contract.py",
            "verification": "pytest tests/test_contract.py",
        }]
    })
    artifact = tmp_path / "evidence.txt"
    artifact.write_text("passed\n", encoding="utf-8")
    contract.advance_requirement("contract-test", req_id, "verified", {
        "evidence": [{"type": "file", "path": str(artifact), "result": "passed"}]
    })
    contract.advance_requirement("contract-test", req_id, "feedback", {
        "feedback": "useful",
        "reason": "pytest isolation caught contract state leakage",
    })
    gate = contract.gate_status("contract-test")
    assert req_id not in {m["id"] for m in gate["missing"]}


def test_summary_only_skill_cannot_be_selected_as_executed(env):
    _make_contract()
    fake = {
        "name": "ship-code",
        "content": "summary",
        "path": "catalog",
        "layer": "catalog",
        "content_hash": "x",
        "chars": 7,
        "summary_only": True,
    }
    with mock.patch.object(skills_mod, "load_skill", return_value=fake):
        with pytest.raises(contract.ContractError, match="no real SKILL.md"):
            contract.select_skills("contract-test", {
                "selected": [{
                    "name": "ship-code",
                    "dimension": "测试",
                    "reason": "candidate looked relevant enough",
                }]
            })


def test_github_dimension_requires_inspect_and_mechanism_for_adoption(env):
    _make_contract()
    req_id = "github:01-python-cli"
    with pytest.raises(contract.ContractError, match="inspect"):
        _advance_through("contract-test", req_id, {
            "source": "connector",
            "query": "python cli workflow",
            "decision": "adopted",
            "repo": "x/y",
        })
    req = _advance_through("contract-test", req_id, {
        "source": "connector",
        "query": "python cli workflow",
        "decision": "adopted",
        "repo": "x/y",
        "candidates": [{"full_name": "x/y"}],
        "inspect": {"readme": "workflow state machine documentation", "tree": "src/app/transitions.py", "manifest": "pyproject.toml dependencies"},
        "mechanism": "explicit state transitions with preconditions",
        "implementation_target": "app/contract.py advance_requirement",
        "comparison": "sample rejects skipped transitions like the reference state machine",
    })
    assert req["status"] == "verified"


def test_ambiguous_domain_and_memory_decisions_are_not_fake_done(env):
    _make_contract(
        run_id="ambiguous-test",
        ambiguous=True,
        memory_items=[{"type": "lesson", "lesson_id": "l1", "rule": "check evidence"}],
    )
    gate = contract.gate_status("ambiguous-test")
    assert {"domain_routing", "memory_recall"} <= {m["id"] for m in gate["missing"]}
    with pytest.raises(contract.ContractError, match="confirmation"):
        _advance_through("ambiguous-test", "domain_routing", {
            "routing": {"domain": "backend_cli"}
        })
    _advance_through("ambiguous-test", "domain_routing", {
        "routing": {"domain": "backend_cli", "confirmation": "user chose whole ecosystem upgrade"}
    })
    with pytest.raises(contract.ContractError, match="memory decisions missing"):
        _advance_through("ambiguous-test", "memory_recall", {"decisions": []})
    _advance_through("ambiguous-test", "memory_recall", {
        "decisions": [{"item_id": "lesson:l1", "decision": "applied", "reason": "evidence gate design"}]
    })


def test_submit_blocks_until_contract_complete_then_auto_reflects(env, tmp_path, capsys):
    _make_contract(run_id="submit-test")
    assert cli.main(["submit", "submit-test", json.dumps({"status": "completed"})]) == 2
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["error"] == "delivery_gate_blocked"
    assert blocked["missing"]

    contract.select_skills("submit-test", {
        "selected": [],
        "zero_reason": "no local skill matched the contract state machine task",
        "rejected": [{
            "name": "ship-code",
            "reason": "generic testing summary did not cover evidence contracts",
        }],
    })
    _advance_through("submit-test", "core_skills", {
        "applications": [
            {"skill": name, "rule": "follow rule", "action": "applied in code", "evidence_ref": "tests", "result": "contract tests passed"}
            for name in autopilot.CORE_SIX_SKILLS
        ]
    })
    contract.advance_requirement("submit-test", "github:01-python-cli", "rejected", {
        "source": "connector",
        "query": "python cli workflow",
        "decision": "no_fit",
        "candidates": [],
        "reason": "connector search returned no repository matching the evidence contract mechanism",
    })
    blueprint = tmp_path / "EXECUTION_PROMPT.md"
    blueprint.write_text("# blueprint\n", encoding="utf-8")
    _advance_through("submit-test", "blueprint", {
        "path": str(blueprint),
        "skill_rules": ["evidence before delivery"],
    }, actor="ecosystem")
    _advance_through("submit-test", "direction_lock", {
        "direction": "contract state machine",
        "project_scope": "project:test",
    }, actor="ecosystem")
    review = tmp_path / "review.md"
    findings = [
        "gate override bypasses incomplete contract",
        "hash chain does not protect requirement status",
        "manual acceptance payload can fake verification",
    ]
    review.write_text("\n".join(findings) + "\n", encoding="utf-8")
    _advance_through("submit-test", "independent_review", {
        "reviewer_id": "reviewer-1",
        "report_path": str(review),
        "findings": findings,
        "fixes": ["removed override", "bound snapshot digest", "tool-only acceptance"],
        "reverify_result": "pytest passed",
    })
    _advance_through("submit-test", "acceptance_verify", {
        "pass": True,
        "target": str(tmp_path),
        "test_command": "pytest -q",
    }, actor="ecosystem")
    _advance_through("submit-test", "acceptance_audit", {
        "pass": True,
        "target": str(tmp_path),
        "blocking_count": 0,
    }, actor="ecosystem")
    _advance_through("submit-test", "verifier_checkpoint", {
        "pass": True,
        "target": str(tmp_path),
        "verdict": "PASS",
    }, actor="ecosystem")

    assert cli.main(["submit", "submit-test", json.dumps({"status": "completed"})]) == 0
    submitted = json.loads(capsys.readouterr().out)
    assert submitted["contract_gate"]["pass"] is True
    assert Path(submitted["reflection"]["report_path"]).is_file()
    assert contract.load_contract("submit-test")["status"] == "completed"


def test_contract_hash_chain_detects_tampering(env):
    _make_contract(run_id="tamper-test")
    path = contract.contract_path("tamper-test")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["events"][0]["to_status"] = "completed"
    path.write_text(json.dumps(data), encoding="utf-8")
    gate = contract.gate_status("tamper-test")
    assert gate["hash_chain_ok"] is False
    assert gate["pass"] is False


def test_autopilot_start_creates_contract_and_candidates_are_not_picked(env):
    def fake_dimension(dimension, query, **kwargs):
        return {
            "dimension": dimension,
            "github_query": query,
            "status": "discovered",
            "source": "ecosystem",
            "candidates": [{"full_name": "x/y", "stars": 1000}],
            "error": None,
        }

    with mock.patch.object(skills_mod, "search_github_dimension", side_effect=fake_dimension):
        pack = autopilot.autopilot_start(
            "做一个视频动画转场演示",
            auto_github=True,
            project_dir=str(env),
            direction="video transition demo",
        )
    assert pack["contract"]["gate"]["pass"] is False
    assert pack["picked_skills"][0]["status"] == "candidate_not_selected"
    assert all(d["status"] == "discovered" for d in pack["dimension_checklist"])
    assert pack["delivery_skills_loaded"][0]["name"] == "ship-content"
    assert pack["delivery_skills_loaded"][0]["content"]
    assert contract.contract_exists(pack["run_id"])


def test_auto_discover_loads_local_skill_content(env):
    result = skills_mod.auto_discover_skills(
        "python testing pytest patterns",
        domain="backend_cli",
        top_k=1,
        min_score=1,
        allow_external=False,
        run_id="auto-discover-test",
    )
    assert result["loaded_skills"]
    assert result["loaded_skills"][0]["content"]
    assert result["selected"][0]["execution_status"] in {
        "loaded_not_applied", "summary_only_not_executable"
    }


def test_gate_override_na_abuse_and_manual_acceptance_are_blocked(env, capsys):
    _make_contract(run_id="bypass-test")
    assert cli.main([
        "submit", "bypass-test",
        json.dumps({"status": "completed", "gate_override_reason": "trust me"}),
    ]) == 2
    capsys.readouterr()
    with pytest.raises(contract.ContractError, match="cannot be marked not_applicable"):
        contract.advance_requirement("bypass-test", "independent_review", "not_applicable", {
            "reason_code": "no_visual_target",
            "evidence": "this is not a visual task at all",
        })
    with pytest.raises(contract.ContractError, match="producing tool"):
        contract.advance_requirement("bypass-test", "acceptance_verify", "discovered", {
            "pass": True, "target": str(env),
        })


def test_requirement_tampering_breaks_gate(env):
    _make_contract(run_id="req-tamper-test")
    path = contract.contract_path("req-tamper-test")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["requirements"][0]["status"] = "feedback"
    path.write_text(json.dumps(data), encoding="utf-8")
    gate = contract.gate_status("req-tamper-test")
    assert gate["hash_chain_ok"] is False
    assert gate["pass"] is False
