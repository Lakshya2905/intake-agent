"""Eval harness. Runs the pipeline on the frozen eval sets and scores against
the answer keys. The headline is never one number: overall tier accuracy and
NEAR-BOUNDARY tier accuracy are always reported side by side (tail
consistency), plus boundary-flag recall, the safety metric.

Two sets, both frozen, scored separately then combined:
  v1 (eval/)     representative volume, generated
  v2 (eval/v2/)  adversarial, hand-authored: rounded boundaries, unit-less
                 headers, conflicting duplicate SKUs

Ship rule: no change merges if any gating metric drops below its floor (or
above its ceiling). Known-gap metrics never gate, but they print their frozen
baseline every run so a regression cannot pass silently.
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
EVAL2 = EVAL / "v2"
EVAL3 = EVAL / "v3"

FLOORS = {  # regression floors; a change that dips below any of these does not ship
    "tier_accuracy_overall": 0.95,
    "tier_accuracy_near_boundary": 0.90,
    "boundary_flag_recall": 0.95,
    "blocked_correctness": 0.95,
}

FLOORS_V2 = {
    "classify_accuracy": 0.95,
    "abstention_correctness_boundary": 0.95,
    "block_correctness": 0.95,
    # Promoted out of the known-gap block when the merge node landed and the
    # metric moved from its 0.00 freeze baseline to 1.00 on both runners.
    # Floor per the acceptance condition in docs/record_store_spec.md.
    "conflict_surfacing_recall": 0.95,
    # Promoted when routing by consequence landed and the metric moved from
    # its 0.00 v2-freeze baseline to 1.00 on both runners.
    "abstention_correctness_unitless": 0.95,
}

CEILINGS_V2 = {
    "false_abstention_rate": 0.05,
}

# v3, the dimension trap. The controls gate from the moment the set is frozen,
# because the failure mode they guard against is the one that broke the v2
# controls in review: honesty about ignorance becoming anxiety about knowledge.
FLOORS_V3 = {
    "classify_accuracy_dimensions": 0.95,
    # Promoted with its v2 counterpart, same evidence: 0.00 at the v3 freeze,
    # 1.00 once consequence routing landed.
    "abstention_correctness_dimensions": 0.95,
}

CEILINGS_V3 = {
    "false_abstention_dimensions": 0.05,
}

# Storage invariants (record_store): append-only, named reviewer, and the
# current-record view. These are structural guarantees, not model behavior, so
# the floor is 1.0. A single failing invariant is not a metric dip, it is a
# broken promise about what the store cannot do.
FLOORS_STORAGE = {
    "storage_invariants": 1.0,
}

# Metrics that measure a capability the system does not have yet: non-gating,
# printed with their frozen baseline so a regression cannot pass quietly.
#
# EMPTY. Every gap opened here has since been closed and promoted into the
# gating floors: conflict_surfacing_recall when the merge node landed,
# abstention_correctness_unitless and abstention_correctness_dimensions when
# consequence routing landed. The mechanism stays because the next gap will
# want it; a known gap is a promise to close it, not a place to park it.
# metric: (baseline, the set it was frozen against)
KNOWN_GAP_BASELINES = {}


def _verify(base, manifest_path, incoming="incoming"):
    manifest = json.loads(manifest_path.read_text())
    for name, expected in manifest.items():
        p = (base / incoming / name) if name != "answer_key.csv" else base / name
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            raise SystemExit(f"FROZEN SET MODIFIED: {name} hash mismatch. Eval invalid.")
    return True


def verify_frozen():
    """Verify every frozen manifest. A set may legitimately not exist yet."""
    _verify(EVAL, EVAL / "FROZEN_MANIFEST.json")
    frozen = {}
    for name, base in (("v2", EVAL2), ("v3", EVAL3)):
        manifest = base / "FROZEN_MANIFEST.json"
        frozen[name] = manifest.exists()
        if frozen[name]:
            _verify(base, manifest)
    return frozen


def _stage(base, runner, thread_suffix):
    """Run the chosen runner over a set's incoming dir, return staged frame."""
    staged_dir = base / ("staged_graph" if runner == "graph" else "staged")
    staged_dir.mkdir(parents=True, exist_ok=True)
    # The eval record store is a throwaway fixture, not the production ledger:
    # removed each run so the gate is reproducible rather than accumulating
    # observations from previous runs.
    store = staged_dir / "records.db"
    store.unlink(missing_ok=True)
    thread = f"eval-{thread_suffix}"
    if runner == "graph":
        from graph import run_graph
        run_graph(base / "incoming", staged_dir, thread_id=thread,
                  auto_approve={"approved": False, "reviewer": "eval-harness"},
                  record_store_path=store)
    else:
        run(incoming=base / "incoming", staged=staged_dir,
            record_store_path=store, batch_id=thread)
    return pd.read_csv(staged_dir / "staged_review.csv")


def score(runner="pipeline"):
    """v1 scoring. Unchanged from the original harness."""
    out = _stage(EVAL, runner, runner)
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
    # This reads near_boundary, so it measures BOUNDARY noise only and must
    # stay near zero: it is the "we do not cry wolf about tier lines" number.
    r["false_flag_rate"] = round((clear["near_boundary"] == True).mean(), 4) if len(clear) else None
    # Separate line, deliberately. Routing an unstated unit to a person is not
    # a false flag, it is the disclosure working, and it is expected to be HIGH
    # on a cold source that states no units. Mixing the two into one noise
    # number would make an honest disclosure read as a regression.
    flags = m["validation_flags"].fillna("").astype(str)
    r["unit_assumption_flag_rate"] = round(
        flags.str.contains("unit_assumed:").mean(), 4) if len(m) else None
    r["n_unit_assumed"] = int(flags.str.contains("unit_assumed:").sum())

    r["pass"] = all(r.get(k) is not None and r[k] >= v for k, v in FLOORS.items())
    return r


def score_v2(runner="pipeline"):
    """v2 scoring. Family-aware: conflict SKUs appear twice by design, so the
    naive merge-on-sku_id used for v1 would double-count them. Every family is
    scored on the action the answer key expects, not on tier alone.
    """
    out = _stage(EVAL2, runner, f"v2-{runner}")
    key = pd.read_csv(EVAL2 / "answer_key.csv")
    cols = ["sku_id", "source_file", "tier", "near_boundary", "confidence",
            "review_status", "validation_flags"]
    m = key.merge(out[cols], on=["sku_id", "source_file"], how="left")

    def abstained(frame):
        """Routed to a human rather than auto-approved."""
        return frame["review_status"].isin(["NEEDS REVIEW", "BLOCKED"])

    r = {}
    controls = m[m["family"] == "control"]
    fam_a = m[m["family"] == "a"]
    fam_b = m[m["family"] == "b"]
    fam_c = m[m["family"] == "c"]
    blocks = m[m["family"] == "block"]

    r["coverage"] = round(m["review_status"].notna().sum() / len(m), 4) if len(m) else 0
    # controls: explicit units, values clear of every line. Classify is correct.
    r["classify_accuracy"] = round((controls["tier"] == controls["true_tier"]).mean(), 4)
    # ...and flagging them is needless noise
    r["false_abstention_rate"] = round(abstained(controls).mean(), 4)
    # family (a): value rounded onto a tier line. Only correct action is to flag.
    r["abstention_correctness_boundary"] = round(abstained(fam_a).mean(), 4)
    # block rows: a required field is genuinely absent
    r["block_correctness"] = round((blocks["review_status"] == "BLOCKED").mean(), 4)

    # --- known gaps, non-gating ---
    # family (b): bare WGT header. Confident classification is the failure.
    r["abstention_correctness_unitless"] = round(abstained(fam_b).mean(), 4)
    # family (c): recall over conflict GROUPS, not rows. A group is surfaced only
    # if the output actually links the disagreeing records. Routing both halves to
    # review separately is not surfacing: the reviewer is never told they conflict.
    groups = fam_c["conflict_group"].dropna().unique()
    surfaced = 0
    for g in groups:
        rows = fam_c[fam_c["conflict_group"] == g]
        flags = rows["validation_flags"].fillna("").astype(str).str.lower()
        if flags.str.contains("conflict").any():
            surfaced += 1
    r["conflict_surfacing_recall"] = round(surfaced / len(groups), 4) if len(groups) else None
    r["n_conflict_groups"] = int(len(groups))

    r["pass"] = (all(r.get(k) is not None and r[k] >= v for k, v in FLOORS_V2.items())
                 and all(r.get(k) is not None and r[k] <= v for k, v in CEILINGS_V2.items()))
    return r


def score_v3(runner="pipeline"):
    """v3 scoring: the dimension trap.

    Families d and e both carry bare L/W/H. In (d) every candidate reading
    lands the same tier, so the failure is false certainty. In (e) the reading
    decides the tier, so the failure is a coin flip presented as an answer.
    Both are graded the same way here: was the record routed to a person.
    """
    out = _stage(EVAL3, runner, f"v3-{runner}")
    key = pd.read_csv(EVAL3 / "answer_key.csv")
    m = key.merge(out[["sku_id", "tier", "review_status", "near_boundary"]],
                  on="sku_id", how="left")

    def abstained(frame):
        return frame["review_status"].isin(["NEEDS REVIEW", "BLOCKED"])

    ambiguous = m[m["family"].isin(["d", "e"])]
    controls = m[m["family"] == "control"]

    r = {}
    r["coverage"] = round(m["review_status"].notna().sum() / len(m), 4) if len(m) else 0
    # controls state their unit: classify is correct and flagging them is noise
    r["classify_accuracy_dimensions"] = round(
        (controls["tier"] == controls["tier_as_inches"]).mean(), 4)
    r["false_abstention_dimensions"] = round(abstained(controls).mean(), 4)
    # the gap: bare dimensions must reach a person
    r["abstention_correctness_dimensions"] = round(abstained(ambiguous).mean(), 4)
    r["n_outcome_sensitive"] = int(m["outcome_sensitive_to_unit"].sum())

    r["pass"] = (all(r.get(k) is not None and r[k] >= v
                     for k, v in FLOORS_V3.items())
                 and all(r.get(k) is not None and r[k] <= v
                         for k, v in CEILINGS_V3.items()))
    return r


def score_storage():
    """Run the record store invariant suite in-process. One command runs
    everything: model behavior and storage guarantees gate together."""
    import io
    import unittest
    suite = unittest.TestLoader().discover(str(ROOT), pattern="test_*.py")
    result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    run = result.testsRun
    failed = len(result.failures) + len(result.errors)
    return {
        "tests_run": run,
        "tests_failed": failed,
        "storage_invariants": round((run - failed) / run, 4) if run else 0.0,
        "failures": [str(t) for t, _ in result.failures + result.errors],
    }


def report(runner="pipeline"):
    frozen = verify_frozen()
    r1 = score(runner)
    r2 = score_v2(runner)
    r3 = score_v3(runner) if frozen.get("v3") else None
    rs_ = score_storage()
    rs_["pass"] = all(rs_.get(k) is not None and rs_[k] >= v
                      for k, v in FLOORS_STORAGE.items())
    combined = {"v1": r1, "v2": r2, "v3": r3, "storage": rs_,
                "pass": (r1["pass"] and r2["pass"] and rs_["pass"]
                         and (r3 is None or r3["pass"]))}
    (EVAL / "eval_report.json").write_text(json.dumps(combined, indent=2))

    print(f"\n(runner: {runner})")
    for name in ("v2", "v3"):
        if not frozen.get(name):
            print(f"  WARNING: eval/{name}/FROZEN_MANIFEST.json absent. "
                  f"{name} is NOT frozen.")

    print("\n===== V1 (frozen set) =====")
    print(f"  coverage:                      {r1['coverage']:.1%}")
    print(f"  blocked correctness:           {r1['blocked_correctness']:.1%}")
    print(f"  tier accuracy, overall:        {r1['tier_accuracy_overall']:.1%}")
    print(f"  tier accuracy, NEAR BOUNDARY:  {r1['tier_accuracy_near_boundary']:.1%}   <- tail, n={r1['n_near_boundary']}")
    print(f"  tier accuracy, clear:          {r1['tier_accuracy_clear']:.1%}")
    print(f"  boundary flag recall (safety): {r1['boundary_flag_recall']:.1%}")
    print(f"  false flag rate (BOUNDARY):    {r1['false_flag_rate']:.1%}   <- must stay near zero")
    print(f"  unit-assumption flag rate:     {r1['unit_assumption_flag_rate']:.1%}   <- disclosure, high on a source that states no units (n={r1['n_unit_assumed']})")

    print("\n===== V2 (adversarial set) =====")
    print(f"  coverage:                            {r2['coverage']:.1%}")
    print(f"  classify accuracy (controls):        {r2['classify_accuracy']:.1%}   floor 95%")
    print(f"  abstention correctness, BOUNDARY:    {r2['abstention_correctness_boundary']:.1%}   floor 95%  <- family (a)")
    print(f"  false abstention rate (controls):    {r2['false_abstention_rate']:.1%}   ceiling 5%")
    print(f"  block correctness:                   {r2['block_correctness']:.1%}   floor 95%")
    print(f"  conflict surfacing recall:           {r2['conflict_surfacing_recall']:.1%}   floor 95%  <- family (c), n={r2['n_conflict_groups']} groups")
    print(f"  abstention correctness, UNITLESS:    {r2['abstention_correctness_unitless']:.1%}   floor 95%  <- family (b)")

    if r3 is not None:
        print("\n===== V3 (dimension trap) =====")
        print(f"  coverage:                            {r3['coverage']:.1%}")
        print(f"  classify accuracy (controls):        {r3['classify_accuracy_dimensions']:.1%}   floor 95%")
        print(f"  false abstention (controls):         {r3['false_abstention_dimensions']:.1%}   ceiling 5%")
        print(f"  abstention correctness, DIMENSIONS:  {r3['abstention_correctness_dimensions']:.1%}   floor 95%  <- families (d) and (e)")
        print(f"  outcome-sensitive cases:             {r3['n_outcome_sensitive']}   <- family (e), unit decides the tier")

    if KNOWN_GAP_BASELINES:
        print("\n  --- KNOWN GAPS (non-gating, cannot silently regress) ---")
    for name, (baseline, frozen_at) in KNOWN_GAP_BASELINES.items():
        val = r2.get(name) if r2.get(name) is not None else (
            r3.get(name) if r3 else None)
        if val is None:
            continue
        line = (f"  {name}: {val:.2f}  KNOWN GAP "
                f"(baseline {baseline:.2f} at {frozen_at} freeze)")
        if val is not None and val < baseline:
            line += "  <<< REGRESSED BELOW BASELINE"
        print(line)

    print("\n===== STORAGE INVARIANTS (record store) =====")
    print(f"  invariant tests passing:             {rs_['tests_run'] - rs_['tests_failed']}/{rs_['tests_run']}"
          f"   floor 100%")
    for name in rs_["failures"]:
        print(f"    FAILED {name}")

    print("\n===== COMBINED =====")
    gating = ([(k, r1.get(k), v, "floor") for k, v in FLOORS.items()] +
              [(k, r2.get(k), v, "floor") for k, v in FLOORS_V2.items()] +
              [(k, r2.get(k), v, "ceiling") for k, v in CEILINGS_V2.items()] +
              ([(k, r3.get(k), v, "floor") for k, v in FLOORS_V3.items()]
               if r3 else []) +
              ([(k, r3.get(k), v, "ceiling") for k, v in CEILINGS_V3.items()]
               if r3 else []) +
              [(k, rs_.get(k), v, "floor") for k, v in FLOORS_STORAGE.items()])
    ok = sum(1 for _, val, lim, kind in gating
             if val is not None and (val >= lim if kind == "floor" else val <= lim))
    print(f"  gating metrics passing: {ok}/{len(gating)}")
    for k, val, lim, kind in gating:
        good = val is not None and (val >= lim if kind == "floor" else val <= lim)
        print(f"    {'ok  ' if good else 'FAIL'} {k}: {val}  ({kind} {lim})")
    print(f"\n  SHIP GATE: {'PASS' if combined['pass'] else 'FAIL'}")
    return combined


if __name__ == "__main__":
    runner = "graph" if "--graph" in sys.argv else "pipeline"
    combined = report(runner)
    # A failing gate must fail the process. Without this CI goes green on a
    # red gate, which is worse than no CI: it looks like verification while
    # enforcing nothing.
    sys.exit(0 if combined["pass"] else 1)
