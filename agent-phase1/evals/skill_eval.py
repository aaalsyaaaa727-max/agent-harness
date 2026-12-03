"""Deterministic skill retrieval & picker evaluator (v2).

Quantifies Top-3 hit rate, MRR (Mean Reciprocal Rank), and false-positive
pick rate on `evals/skill_cases.json` without any external API call.

Usage:
  python -m evals.skill_eval
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CASES_PATH = PROJECT_ROOT / "evals" / "skill_cases.json"

sys.path.insert(0, str(PROJECT_ROOT))
from app import skills as skills_mod  # noqa: E402


def run_skill_eval(cases_path: Path = CASES_PATH) -> dict:
    data = json.loads(cases_path.read_text(encoding="utf-8"))
    catalog_items = data["catalog_fixture"]
    cases = data["cases"]

    with tempfile.TemporaryDirectory(prefix="skill_eval_") as tmp:
        tmp_dir = Path(tmp)
        bi_path = tmp_dir / "bilingual.json"
        ref_path = tmp_dir / "refined.json"
        empty_local = tmp_dir / "custom-skills"
        empty_local.mkdir()
        payload = {"total": len(catalog_items), "skills": catalog_items}
        bi_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        ref_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        results: list[dict] = []
        pos_total = 0
        pos_hits = 0
        rr_sum = 0.0
        fp_violations = 0
        neg_total = 0
        neg_clean = 0

        for case in cases:
            res = skills_mod.pick_skills(
                case["task"],
                max_pick=3,
                min_score=8.0,
                use_feedback=False,
                skills_dir=PROJECT_ROOT / "skills",
                custom_dir=empty_local,
                bilingual_path=bi_path,
                refined_path=ref_path,
            )
            picked_names = [p["name"] for p in res["picked"]]
            expected_any = case.get("expected_any") or []
            forbidden = set(case.get("forbidden_picked") or [])
            expect_non_empty = bool(case.get("expect_non_empty", True))

            hit_forbidden = sorted(forbidden & set(picked_names))
            if hit_forbidden:
                fp_violations += 1

            rr = 0.0
            if expect_non_empty:
                pos_total += 1
                for idx, name in enumerate(picked_names, start=1):
                    if name in expected_any:
                        rr = 1.0 / idx
                        break
                if rr > 0:
                    pos_hits += 1
                rr_sum += rr
                passed = (rr > 0) and (not hit_forbidden)
            else:
                neg_total += 1
                passed = (len(picked_names) == 0) and (not hit_forbidden)
                if passed:
                    neg_clean += 1

            results.append({
                "case_id": case["case_id"],
                "task": case["task"],
                "picked": picked_names,
                "expected_any": expected_any,
                "hit_forbidden": hit_forbidden,
                "rr": round(rr, 3),
                "pass": passed,
            })

    total = len(results)
    passed_total = sum(1 for r in results if r["pass"])
    return {
        "total": total,
        "passed": passed_total,
        "overall_pass_rate": round(passed_total / total, 4) if total else 0.0,
        "positive_top3_hit_rate": round(pos_hits / pos_total, 4) if pos_total else 0.0,
        "mrr": round(rr_sum / pos_total, 4) if pos_total else 0.0,
        "negative_clean_rate": round(neg_clean / neg_total, 4) if neg_total else 0.0,
        "forbidden_violations": fp_violations,
        "results": results,
    }


def main() -> int:
    report = run_skill_eval()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_pass_rate"] == 1.0 else 2


if __name__ == "__main__":
    sys.exit(main())
