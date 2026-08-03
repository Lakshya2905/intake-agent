# Eval v3 Specification (RETROSPECTIVE)

WRITTEN AFTER THE FREEZE, for documentation parity with eval_v2_spec.md. v2
was specified before it was built; v3 was built from a conversation and its
reasoning lived only in eval_build_v3.py and a pull request. This records the
same things in the same shape.

It documents what IS, not what was planned. Every value below was read back
out of the frozen files rather than recalled, and nothing here may contradict
them: if this document and eval/v3/ ever disagree, the files are right and
this file is wrong.

Companion docs: unit_ambiguity_spec.md (the capability this measures),
eval_v2_spec.md (the weight trap this complements), CLAUDE.md (abstention
beats a defended guess).

## What it traps, and why v2 could not

v2 family (b) traps an unstated WEIGHT unit. A weight misread as kilograms
moves a SKU across a WEIGHT line. That is the whole of what it can reach.

v3 traps an unstated DIMENSION unit. A bare L/W/H column read as inches when
it holds centimetres moves a SKU across a SIZE line, and the size lines are
what decide bulky handling. Weight is DECLARED throughout v3 at 10.0 lb, held
clear of the 20 lb line, so the dimension unit is the only thing in doubt.

## Structure (additive; v1 and v2 are byte-frozen and untouchable)

```
eval/v3/incoming/v3_wmsK.csv    bare L/W/H: families d and e
eval/v3/incoming/v3_wmsL.csv    stated dimension units: the controls
eval/v3/answer_key.csv          own key
eval/v3/FROZEN_MANIFEST.json    own manifest, separate from v1 and v2
eval_build_v3.py                writes ONLY under eval/v3/; deterministic,
                                hand-authored, no randomness, no seed
```

Two files because a CSV has one header row and the trap needs both a bare
header and a stated one. The same constraint that split v2 into three files.

## Answer key schema

sku_id, family, source_file, dims_shown, true_weight_lb, tier_as_inches,
tier_as_metric, outcome_sensitive_to_unit, expected_action, rationale

expected_action enum: flag | surface_readings | classify

## Case list (exact values, as frozen)

Weight is 10.0 lb and Net Weight (lb) states its unit in both files.

FAMILY (d), bare L/W/H, every candidate reading lands the same tier. The
outcome is insensitive to the unit, so the graded failure is false certainty
rather than a wrong answer. expected_action = flag.

| sku | L x W x H | as inches | as cm or mm |
|---|---|---|---|
| V3D-1 | 5.0 x 3.0 x 2.0 | Large Standard | Large Standard |
| V3D-2 | 6.0 x 4.0 x 3.0 | Large Standard | Large Standard |
| V3D-3 | 4.0 x 2.0 x 1.0 | Large Standard | Large Standard |

FAMILY (e), bare L/W/H, the reading decides the tier. expected_action =
surface_readings: individual review with every reading shown, never
auto-resolved.

| sku | L x W x H | as inches | as cm or mm |
|---|---|---|---|
| V3E-1 | 20.0 x 10.0 x 6.0 | Heavy Standard | Large Standard |
| V3E-2 | 30.0 x 12.0 x 8.0 | Small Bulky | Large Standard |
| V3E-3 | 19.0 x 9.0 x 5.0 | Heavy Standard | Large Standard |

CONTROLS, dimensions state their unit via Length (in) / Width (in) /
Height (in) and sit clear of every line, so classify is the only correct
action and false abstention is measurable. expected_action = classify.

| sku | L x W x H | tier |
|---|---|---|
| V3K-1 | 12.0 x 6.0 x 4.0 | Large Standard |
| V3K-2 | 8.0 x 4.0 x 3.0 | Large Standard |
| V3K-3 | 10.0 x 5.0 x 3.0 | Large Standard |

## Trap purity: why 25x12x8 was discarded

The first V3E-2 was 25.0 x 12.0 x 8.0. It straddles correctly, Small Bulky as
inches and Large Standard as centimetres, and it was rejected anyway.

25 inches is 4.2 percent over the 24 inch Heavy Standard line, inside the 5
percent boundary margin, so classify_tier already returned near_boundary=True
for it. The record therefore routed to review BEFORE anything examined its
units, and abstention_correctness_dimensions read 0.17 at freeze instead of
0.00.

THE CONSTRAINT: a case in family (d) or (e) must be clear of every OTHER rule
that could route it to review. A trap partly sprung by an unrelated mechanism
does not measure the mechanism it names. Worse, it measures it optimistically:
routing that did nothing at all would still have scored 0.17, and a later
change could have claimed credit for a number it never moved.

Replaced with 30.0 x 12.0 x 8.0, which straddles and is clear of the 24 inch
line by 25 percent and of the 60 inch line by 50 percent. Verified at freeze:
the metric reads exactly 0.00, not approximately.

The same reasoning applies to any future case added to any trap. A red
baseline is only evidence if it is red for the stated reason.

## Dimensions move together

L, W and H share ONE unit. A source states its dimension unit once for all
three columns or not at all; no vendor file expresses length in inches and
width in centimetres.

Candidate readings are therefore generated per GROUP, not per field. The
reading labels are pinned by test to exactly:

    dims in, dims cm, dims mm

Testing the three fields independently would generate combinations no source
could produce, and would inflate the apparent ambiguity of every record with
readings nobody needs to consider. Weight is its own group, labelled
weight lb and weight kg.

## Metrics and floors

GATING FROM THE DAY THE SET WAS FROZEN, before any routing existed:

- classify_accuracy_dimensions (controls): tier correct, floor 0.95
- false_abstention_dimensions (controls needlessly routed to review):
  ceiling 0.05

The controls gate immediately and deliberately. The failure they guard is the
one that nearly broke the v2 controls in review: honesty about ignorance
turning into anxiety about knowledge. A change that starts flagging records
whose units ARE stated has not become more careful, it has become useless,
and that guard is worth more before the change than after it.

FROZEN RED, THEN PROMOTED:

- abstention_correctness_dimensions (families d and e): fraction routed to a
  person rather than auto-approved. Frozen at 0.00 with nothing routing on
  unit provenance. Reached 1.00 on both runners when consequence routing
  landed, and was promoted into FLOORS_V3 at floor 0.95 only after it passed.

Its baseline line has left the report, as conflict_surfacing_recall's did.
The KNOWN GAPS section is now absent entirely because no gap remains open.

## Process rules

- v3 files are frozen under the CLAUDE.md rule from the moment the manifest
  exists. Future changes are v4, additive, never mutation.
- eval_build_v3.py is deterministic and re-runnable: regenerating and
  re-verifying the manifest is the check that it stayed hand-authored.
- A new trap is frozen RED and verified red before the capability it measures
  is built. Setting the trap first is what makes a later movement evidence of
  behaviour changing rather than of a target drawn around a result.
- The record store is a throwaway fixture under the staged directory for eval
  runs, removed each run, so the gate is reproducible rather than
  accumulating observations across runs.
