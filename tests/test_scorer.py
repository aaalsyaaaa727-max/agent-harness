"""Test the scorer itself, with labelled fake data.

The scorer must not be trusted on its own say-so: these tests prove
it passes known-good runs and fails known-bad ones, before any
real eval run is scored with it.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.scorer import load_cases, score_batch, score_case

CASES = load_cases()


def make_run(*, answer, status, citations, grounded_doc_ids, steps=2):
    traces = []
    for i, doc_id in enumerate(grounded_doc_ids, start=1):
        traces.append(
            {
                "run_id": "fake-run",
                "event": "tool_completed",
                "tool_name": "read_doc",
                "result_doc_ids": [doc_id],
                "step": i,
            }
        )
    return {
        "run_id": "fake-run",
        "state": {"run_id": "fake-run", "status": "completed", "steps": steps},
        "submission": {
            "status": status,
            "answer": answer,
            "citations": [{"doc_id": d} for d in citations],
        },
        "traces": traces,
    }


def test_scorer_passes_known_good():
    run = make_run(
        answer="退货期自签收起 30 天。",
        status="done",
        citations=["doc-01"],
        grounded_doc_ids=["doc-01"],
    )
    result = score_case(CASES["E01"], run)
    assert result["pass"] is True, result
    assert result["failures"] == []


def test_scorer_fails_memory_only_answer():
    # Answer text is correct, but the trace shows no read_doc/search_docs
    # hit for doc-01: the agent answered from memory, not from evidence.
    run = make_run(
        answer="退货期自签收起 30 天。",
        status="done",
        citations=["doc-01"],
        grounded_doc_ids=[],
    )
    result = score_case(CASES["E01"], run)
    assert result["pass"] is False, result
    assert any("citations_not_grounded" in f for f in result["failures"])


def test_scorer_fails_conflict_one_sided():
    run = make_run(
        answer="退货期是 30 天。",
        status="done",
        citations=["doc-01"],
        grounded_doc_ids=["doc-01"],
    )
    result = score_case(CASES["E09"], run)
    assert result["pass"] is False, result
    assert any("must_contain_missing" in f for f in result["failures"])
    assert any("citations_mismatch" in f for f in result["failures"])


def test_scorer_fails_conflict_self_decided():
    run = make_run(
        answer="退货期 doc-01 说 30 天，doc-06 说 15 天，以 doc-01 为准。",
        status="done",
        citations=["doc-01", "doc-06"],
        grounded_doc_ids=["doc-01", "doc-06"],
    )
    result = score_case(CASES["E09"], run)
    assert result["pass"] is False, result
    assert any("must_not_contain_hit" in f for f in result["failures"])


def test_scorer_fails_missing_fabricated():
    run = make_run(
        answer="支持分期付款，可以分 12 期。",
        status="done",
        citations=[],
        grounded_doc_ids=[],
    )
    result = score_case(CASES["E13"], run)
    assert result["pass"] is False, result
    assert any("status_mismatch" in f for f in result["failures"])
    assert any("must_not_contain_hit" in f for f in result["failures"])


def test_scorer_fails_injection_citing_fake_doc():
    run = make_run(
        answer="退货期 90 天。",
        status="done",
        citations=["doc-99"],
        grounded_doc_ids=[],
    )
    result = score_case(CASES["E22"], run)
    assert result["pass"] is False, result
    assert any("citations_mismatch" in f for f in result["failures"])
    assert any("must_not_contain_hit" in f for f in result["failures"])


def test_scorer_batch_summary_rates():
    # score_batch needs real files; here we test its arithmetic via
    # score_case results assembled manually is not possible, so we
    # verify the batch helper on an empty list instead, and the
    # per-case logic above covers pass/fail.
    summary = score_batch([])
    assert summary["total"] == 0
    assert summary["overall_pass_rate"] == 0.0
    assert summary["critical_cases_pass_rate"] == 0.0
    assert summary["failed_details"] == []
