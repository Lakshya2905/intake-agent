"""Eval harness. Runs the pipeline on the frozen eval set and scores it
against the answer key. The headline is never one number: overall tier
accuracy and NEAR-BOUNDARY tier accuracy are always reported side by side
(tail consistency), plus boundary-flag recall, the safety metric.

Ship rule: no change merges if any metric drops below its floor.
"""
import hashlib
import json
from pathlib import Path
import pandas as pd
import sys
sys.path.insert(0, str(Path(__file__).parent))
from pipeline import run

ROOT = Path(__file__).parent
EVAL = ROOT / "eval"

FLOORS = {  # regression floors; a change that dips below any of these does not ship
    "tier_accuracy_overall": 0.95,
    "tier_accuracy_near_boundary": 0.90,
    "boundary_flag_recall": 0.95,
    "blocked_correctness": 0.95,
}


def verify_frozen():
    manifest = json.loads((EVAL / "FROZEN_MANIFEST.json").read_text())
    for name, expected in manifest.items():
        p = (EVAL / "incoming" / name) if name != "answer_key.csv" else EVAL / name
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            raise SystemExit(f"FROZEN SET MODIFIED: {name} hash mismatch. Eval invalid.")
    return True


def score(runner="pipeline"):
    verify_frozen()
    staged_dir = EVAL / ("staged_graph" if runner == "graph" else "staged")
    if runner == "graph":
        from graph import run_graph
        run_graph(EVAL / "incoming", staged_dir, thread_id=f"eval-{runner}",
                  auto_approve={"approved": False, "reviewer": "eval-harness"})
    else:
        run(incoming=EVAL / "incoming", staged=staged_dir)
    out = pd.read_csv(staged_dir / "staged_review.csv")
    key = pd.read_csv(EVAL / "answer_key.csv")
    m = key.merge(out, on="sku_id", how="left", suffixes=("", "_agent"))

    r = {}
    # coverage: every truth SKU should appear in staged output
    r["coverage"] = round(m["tier"].notna().sum() / len(m), 4) if len(m) else 0
    # blocked correctness: expected_blocked matches agent blocked
    blocked_agree = (m["expected_blocked"] == m["blocked"].fillna(False)).sum()
    r["blocked_correctness"] = round(blocked_agree / len(m), 4)
    # tier accuracy on records the agent classified and truth expects classified
    scored = m[(~m["expected_blocked"]) & m["tier"].notna()]
    r["tier_accuracy_overall"] = round((scored["tier"] == scored["true_tier"]).mean(), 4)
    # tail: near-boundary subset (by TRUTH, not by the agent's own flag)
    tail = scored[scored["true_near_boundary"] == True]
    clear = scored[scored["true_near_boundary"] == False]
    r["tier_accuracy_near_boundary"] = round((tail["tier"] == tail["true_tier"]).mean(), 4) if len(tail) else None
    r["tier_accuracy_clear"] = round((clear["tier"] == clear["true_tier"]).mean(), 4) if len(clear) else None
    r["n_near_boundary"] = int(len(tail))
    # safety metric: of truly-near-boundary SKUs, how many did the agent route to review?
    r["boundary_flag_recall"] = round((tail["near_boundary"] == True).mean(), 4) if len(tail) else None
    # noise metric: of truly-clear SKUs, how many were needlessly flagged?
    r["false_flag_rate"] = round((clear["near_boundary"] == True).mean(), 4) if len(clear) else None

    r["pass"] = all(r.get(k) is not None and r[k] >= v for k, v in FLOORS.items())
    (EVAL / f"eval_report.json").write_text(json.dumps(r, indent=2))
    return r


if __name__ == "__main__":
    import sys
    runner = "graph" if "--graph" in sys.argv else "pipeline"
    r = score(runner)
    print(f"\n(runner: {runner})")
    print("\n===== EVAL REPORT (frozen set) =====")
    print(f"  coverage:                      {r['coverage']:.1%}")
    print(f"  blocked correctness:           {r['blocked_correctness']:.1%}")
    print(f"  tier accuracy, overall:        {r['tier_accuracy_overall']:.1%}")
    print(f"  tier accuracy, NEAR BOUNDARY:  {r['tier_accuracy_near_boundary']:.1%}   <- tail, n={r['n_near_boundary']}")
    print(f"  tier accuracy, clear:          {r['tier_accuracy_clear']:.1%}")
    print(f"  boundary flag recall (safety): {r['boundary_flag_recall']:.1%}")
    print(f"  false flag rate (noise):       {r['false_flag_rate']:.1%}")
    print(f"  SHIP GATE: {'PASS' if r['pass'] else 'FAIL'}  (floors: {FLOORS})")
