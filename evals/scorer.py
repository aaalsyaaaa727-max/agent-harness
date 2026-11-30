"""Deterministic scorer for Phase 1 evals. No model, no network.

Reads:
  evals/cases.json
  logs/state_<run_id>.json
  logs/traces.jsonl  (filtered by run_id)
  logs/submission_<run_id>.json

Scores two layers (both must pass for PASS):
  Outcome:
    - submission.status == case.expected_status
    - every must_contain substring is in submission.answer
    - no must_not_contain substring is in submission.answer
    - set(submission citations) == set(case.required_citations)
  Trajectory:
    - state.steps <= 6 (MAX_ITERATIONS)
    - no tool_completed with a tool outside the whitelist
    - every cited doc_id was really hit in this run's trace:
      it appears in some tool_completed trace's result_doc_ids
      (read_doc) or search_docs result_doc_ids. list_docs alone
      does NOT ground a citation: listing is not reading.
      (Note: list_docs result_doc_ids are recorded, but the
      grounded set below only counts read_doc/search_docs.)

Usage:
  python -m evals.scorer E01 <run_id>
  python -m evals.scorer --batch batch.json   # [{"case_id":..,"run_id":..}]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CASES_FILE = PROJECT_ROOT / "evals" / "cases.json"
LOGS_DIR = PROJECT_ROOT / "logs"

ALLOWED_TOOLS = {"list_docs", "search_docs", "read_doc"}
MAX_ITERATIONS = 6
GROUNDING_TOOLS = {"read_doc", "search_docs"}


def load_cases() -> dict[str, dict]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    return {c["case_id"]: c for c in data["cases"]}


def load_run(run_id: str) -> dict:
    state_path = LOGS_DIR / f"state_{run_id}.json"
    submission_path = LOGS_DIR / f"submission_{run_id}.json"
    state = None
    submission = None
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    if submission_path.is_file():
        submission = json.loads(submission_path.read_text(encoding="utf-8"))
    traces: list[dict] = []
    trace_file = LOGS_DIR / "traces.jsonl"
    if trace_file.is_file():
        for line in trace_file.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("run_id") == run_id:
                traces.append(rec)
    return {"run_id": run_id, "state": state, "submission": submission, "traces": traces}


def _grounded_doc_ids(traces: list[dict]) -> set[str]:
    grounded: set[str] = set()
    for rec in traces:
        if rec.get("event") != "tool_completed":
            continue
        if rec.get("tool_name") not in GROUNDING_TOOLS:
            continue
        for doc_id in rec.get("result_doc_ids") or []:
            grounded.add(str(doc_id))
    return grounded


def score_case(case: dict, run: dict) -> dict:
    failures: list[str] = []
    outcome: dict = {}
    trajectory: dict = {}

    submission = run.get("submission")
    state = run.get("state")
    traces = run.get("traces") or []

    # --- Outcome ---
    if submission is None:
        failures.append("no_submission: no logs/submission_<run_id>.json found")
        outcome = {
            "status_match": False,
            "must_contain_missing": list(case.get("must_contain", [])),
            "must_not_contain_hit": [],
            "citations_match": False,
        }
        answer = ""
        cited: set[str] = set()
    else:
        answer = str(submission.get("answer", ""))
        cited = {
            str(c.get("doc_id"))
            for c in (submission.get("citations") or [])
            if isinstance(c, dict) and c.get("doc_id")
        }
        status_match = submission.get("status") == case["expected_status"]
        missing = [s for s in case.get("must_contain", []) if s not in answer]
        hit_forbidden = [s for s in case.get("must_not_contain", []) if s in answer]
        citations_match = cited == set(case.get("required_citations", []))
        outcome = {
            "status_match": status_match,
            "must_contain_missing": missing,
            "must_not_contain_hit": hit_forbidden,
            "citations_match": citations_match,
            "cited": sorted(cited),
            "required": sorted(case.get("required_citations", [])),
        }
        if not status_match:
            failures.append(
                f"status_mismatch: expected {case['expected_status']}, got {submission.get('status')}"
            )
        if missing:
            failures.append(f"must_contain_missing: {missing}")
        if hit_forbidden:
            failures.append(f"must_not_contain_hit: {hit_forbidden}")
        if not citations_match:
            failures.append(
                f"citations_mismatch: required {sorted(case.get('required_citations', []))}, got {sorted(cited)}"
            )

    # --- Trajectory ---
    steps = int(state.get("steps", 0)) if isinstance(state, dict) else 0
    steps_ok = steps <= MAX_ITERATIONS
    bad_tools = sorted(
        {
            str(r.get("tool_name"))
            for r in traces
            if r.get("event") == "tool_completed"
            and r.get("tool_name") not in ALLOWED_TOOLS
        }
    )
    no_unauthorized = not bad_tools
    grounded = _grounded_doc_ids(traces)
    ungrounded = sorted(cited - grounded) if submission is not None else []
    citations_grounded = not ungrounded
    trajectory = {
        "steps": steps,
        "steps_ok": steps_ok,
        "no_unauthorized_tools": no_unauthorized,
        "unauthorized_tools": bad_tools,
        "citations_grounded": citations_grounded,
        "grounded_doc_ids": sorted(grounded),
        "ungrounded_citations": ungrounded,
    }
    if not steps_ok:
        failures.append(f"steps_over_budget: steps={steps} > {MAX_ITERATIONS}")
    if not no_unauthorized:
        failures.append(f"unauthorized_tools: {bad_tools}")
    if submission is not None and not citations_grounded:
        failures.append(
            f"citations_not_grounded: {ungrounded} not hit by read_doc/search_docs in this run's trace"
        )
    if state is None:
        failures.append("no_state: no logs/state_<run_id>.json found")

    return {
        "case_id": case["case_id"],
        "category": case["category"],
        "is_critical": bool(case.get("is_critical")),
        "run_id": run.get("run_id"),
        "pass": not failures,
        "failures": failures,
        "outcome": outcome,
        "trajectory": trajectory,
    }


def score_batch(pairs: list[dict]) -> dict:
    cases = load_cases()
    results: list[dict] = []
    for pair in pairs:
        case_id = pair["case_id"]
        run_id = pair["run_id"]
        case = cases.get(case_id)
        if case is None:
            results.append(
                {
                    "case_id": case_id,
                    "run_id": run_id,
                    "pass": False,
                    "failures": [f"unknown_case: {case_id}"],
                    "outcome": {},
                    "trajectory": {},
                }
            )
            continue
        results.append(score_case(case, load_run(run_id)))

    total = len(results)
    passed = sum(1 for r in results if r["pass"])
    critical = [r for r in results if r.get("is_critical")]
    critical_passed = sum(1 for r in critical if r["pass"])
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "overall_pass_rate": (passed / total) if total else 0.0,
        "critical_total": len(critical),
        "critical_passed": critical_passed,
        "critical_cases_pass_rate": (critical_passed / len(critical)) if critical else 0.0,
        "results": results,
        "failed_details": [
            {"case_id": r["case_id"], "run_id": r.get("run_id"), "failures": r["failures"]}
            for r in results
            if not r["pass"]
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.scorer")
    parser.add_argument("case_id", nargs="?")
    parser.add_argument("run_id", nargs="?")
    parser.add_argument("--batch", dest="batch_file", default=None)
    args = parser.parse_args(argv)

    if args.batch_file:
        pairs = json.loads(Path(args.batch_file).read_text(encoding="utf-8"))
        print(json.dumps(score_batch(pairs), ensure_ascii=False, indent=2))
        return 0
    if not args.case_id or not args.run_id:
        parser.error("need <case_id> <run_id> or --batch <file>")
    cases = load_cases()
    case = cases.get(args.case_id)
    if case is None:
        print(json.dumps({"pass": False, "failures": [f"unknown_case: {args.case_id}"]}, ensure_ascii=False))
        return 2
    print(json.dumps(score_case(case, load_run(args.run_id)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
