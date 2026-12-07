"""v10.6: mandatory core-six, dimension GitHub search, quality ranking, usage ledger."""
from unittest import mock

from app import autopilot, dimensions, handoff, passthrough, pipeline, review_pack, skills as skills_mod, usage_log, verifier


def test_github_queries_english_precise():
    qs = skills_mod._github_queries("液态玻璃转场", "threejs react-three-fiber pbr workbench")
    joined = " ".join(q for q, _ in qs)
    assert "liquid glass" in joined
    assert "transition" in joined
    assert "液态" not in joined
    assert len(qs) <= 3


def test_quality_score_rewards_stars_license_recency():
    good = {"full_name": "a/liquid-glass", "stars": 5000, "forks": 300,
            "license": "MIT", "pushed_at": "2026-12-01",
            "description": "liquid glass ui", "topics": ["liquid-glass"]}
    bad = {"full_name": "b/old", "stars": 60, "forks": 1, "license": "",
           "pushed_at": "2020-01-01", "description": "", "topics": []}
    assert skills_mod._quality_score(good, ["liquid", "glass"])[0] > \
        skills_mod._quality_score(bad, ["liquid", "glass"])[0]


def test_dimension_checklist_video():
    dims = [d["dimension"] for d in dimensions.dimension_checklist("video_media")]
    assert "动画转场" in dims and "字幕对齐" in dims and "画面组件" in dims


def test_usage_log_stats(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_FEATURE_USAGE_LOG", str(tmp_path / "u.jsonl"))
    usage_log.log_feature("skill.recall")
    usage_log.log_feature("skill.recall")
    usage_log.log_feature("github_external_search")
    stats = usage_log.feature_stats()
    assert stats["total"] == 3
    assert stats["by_feature"]["skill.recall"] == 2


def test_autopilot_start_core_six_and_github_search_only(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_FEATURE_USAGE_LOG", str(tmp_path / "u.jsonl"))
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AGENT_MEMORY_DB", str(tmp_path / "memory.db"))
    def fake_dimension(dimension, query, **kwargs):
        return {
            "dimension": dimension,
            "github_query": query,
            "status": "discovered",
            "source": "ecosystem",
            "candidates": [{"full_name": "x/y", "stars": 1000, "quality_score": 30.0}],
            "error": None,
        }
    with mock.patch.object(skills_mod, "search_github_dimension", side_effect=fake_dimension):
        pack = autopilot.autopilot_start("做一个视频动画转场演示", auto_github=True)
    assert [s["name"] for s in pack["core_skills_loaded"]] == list(autopilot.CORE_SIX_SKILLS)
    assert pack["github_candidates"][0]["full_name"] == "x/y"
    assert pack["github_auto_installed"] == []
    assert pack["dimension_checklist"]
    assert all(d["status"] == "discovered" for d in pack["dimension_checklist"])
    assert all(d["candidates"] for d in pack["dimension_checklist"])
    assert pack["execution_checklist"][0]["done"] is False  # loaded, not yet applied
    assert pack["contract"]["gate"]["pass"] is False
    assert (tmp_path / "logs" / f"state_{pack['run_id']}.json").is_file()
    assert (tmp_path / "logs" / "traces.jsonl").is_file()


def test_all_log_paths_respect_isolation_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_LOGS_DIR", str(tmp_path / "logs"))
    assert passthrough.backup_root() == tmp_path / "logs" / "backups"
    assert passthrough.audit_file() == tmp_path / "logs" / "audit.jsonl"
    assert handoff.handoffs_dir() == tmp_path / "logs" / "handoffs"
    assert pipeline._pipe_path("abc123") == tmp_path / "logs" / "pipeline_abc123.json"
