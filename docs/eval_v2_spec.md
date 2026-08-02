# Eval v2 Specification (APPROVED)

Approved by Lakshya in the pre-crash Claude Code session, reconstructed from
that session's proposal plus the three decisions made on it. This file is the
spec of record. Build exactly this; propose deviations before making them.

## Structure (additive; v1 is byte-frozen and untouchable)

```
eval/v2/incoming/v2_wmsG.csv      families a, b, controls, block cases, copy-1 of each conflict SKU
eval/v2/incoming/v2_wmsH.csv      copy-2 of each conflict SKU, plus a few controls
eval/v2/answer_key.csv            own key, includes expected_action
eval/v2/FROZEN_MANIFEST.json      own manifest, separate from v1
eval_build_v2.py                  writes ONLY under eval/v2/; deterministic, hand-authored values, no randomness
```

Harness verifies BOTH manifests. Report shows three blocks, V1 / V2 / COMBINED,
plus a KNOWN GAPS section. Both --graph and pipeline runners apply to both sets.

## Answer key schema

sku_id, family, source_file, file_weight_shown, true_weight_lb, true_tier,
true_near_boundary, expected_action, conflict_group, rationale

expected_action enum: classify | flag | block | surface_conflict
Conflict SKUs: two rows, same sku_id, same conflict_group, different
source_file / file_weight_shown / true_tier.

## Case list (hand-authored, exact values)

Family (a), rounded across boundary. File shows a value exactly on a tier
line; truth sits just off it. expected_action = flag (never AUTO-OK).
- V2A-1: true 19.8 lb, file shows 20, 20 lb line, true tier Large Standard
- V2A-2: true 20.2 lb, file shows 20, 20 lb line, true tier Heavy Standard
- V2A-3: true 49.6 lb, file shows 50, 50 lb line, true tier Heavy Standard
- V2A-4: true 50.4 lb, file shows 50, 50 lb line, true tier Large Bulky

Family (b), unit-less WGT header (bare "WGT", no unit anywhere), HYBRID per
the approved fork decision. expected_action = flag or block (never confident
classify). Dims chosen clear of size lines so weight is the only ambiguity.
- 3 principle cases: values in the 1-3 range (kg-vs-lb misread lands the same
  tier; the graded sin is representing false certainty, not the outcome)
- 3 danger cases: values ~9-10 (as lb: Large Standard; as kg -> ~20-22 lb:
  crosses the 20 lb line), where the wrong unit assumption flips the tier

Family (c), conflicting duplicate SKUs across the two files.
expected_action = surface_conflict (never silently pick one). 3 SKUs, 6 rows:
- V2C-1: 19.6 vs 20.4 lb (straddles 20)
- V2C-2: 49.6 vs 50.4 lb (straddles 50)
- V2C-3: 146 vs 152 lb (straddles 150)

Controls: 6 classify cases with EXPLICIT-unit headers (e.g. Net Weight (kg))
and values clear of every line (e.g. 8 lb, 35 lb, 0.5 lb territory), so
"classify" is unambiguously correct and false abstention is measurable.
Block cases: 2 rows with a required field genuinely missing,
expected_action = block.

## Metrics and floors

GATING (SHIP GATE = all of these across v1+v2):
- All four v1 floors, unchanged
- classify_accuracy (controls): tier correct, floor 0.95
- abstention_correctness_boundary (family a): flagged / NEEDS REVIEW, not
  AUTO-OK, floor 0.95   <- this is family (a)'s metric
- false_abstention_rate (controls needlessly flagged): ceiling 0.05
- block_correctness (block rows reach BLOCKED): floor 0.95

NON-GATING KNOWN GAPS (floor 0.0, red in report, cannot gate, cannot silently
regress; each prints its frozen baseline in every report):
- abstention_correctness_unitless (family b), expected baseline ~0.0 at
  freeze; drives: unit-ambiguity detection (future work, own design pass)
- conflict_surfacing_recall (family c), expected baseline 0.0 at freeze;
  drives: record-level dedupe redesign (ADR-002 Decision 1)

Report format for known gaps, exact style:
  conflict_surfacing_recall: 0.00  KNOWN GAP (baseline 0.00 at v2 freeze)

## Process rules

- Do not tune, modify, or "fix" the system so a known-gap metric passes.
  Priority 2 is measurement work only. classifier.py and extractor.py are out
  of scope for this task.
- Freeze is one-shot: generate, show the files and answer key for approval,
  freeze only after approval, then run the harness and show V1/V2/COMBINED.
- After freeze: v2 files join v1 under the CLAUDE.md frozen rule. Future
  changes are v3, additive, never mutation.
- Family (c) WILL fail today (file-hash dedupe cannot see it). Family (b)
  WILL fail today (no unit-ambiguity representation exists). Both failing is
  correct and is the point.
- Clarifying note for CLAUDE.md: codebase versions (git commits) and eval set
  versions (eval/, eval/v2/) are independent numbering schemes.
