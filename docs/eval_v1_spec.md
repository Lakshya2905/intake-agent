# Eval v1 Specification (RETROSPECTIVE)

WRITTEN AFTER THE FREEZE, for documentation parity with eval_v2_spec.md and
eval_v3_spec.md. v2 was specified before it was built. v3 was built from a
conversation and documented afterwards. v1 was neither: it was the first
frozen set, built before the convention existed, and its reasoning lived only
in eval_build.py and the harness that scores it. This records the same things
in the same shape, so the oldest set is no longer the least documented one.

It documents what IS, not what was planned. Every value below was read back
out of the frozen files rather than recalled, and nothing here may contradict
them: if this document and eval/ ever disagree, the files are right and this
file is wrong.

Companion docs: EVALS.md (the overview, the red-metric method, and why a trap
is frozen before the capability exists), eval_v2_spec.md (the adversarial set
that followed), eval_v3_spec.md (the dimension trap), CLAUDE.md (validation
flags, never fixes).

## What it gates: plumbing, not judgment

v1 is the plumbing set. It asks whether the deterministic machinery is
correct at volume, across vendor conventions that disagree with each other
about everything except that a SKU has a weight and three sides.

Three things, specifically:

- MAPPING. Three files, three naming conventions, 27 source columns in total,
  and every one of them must land on a canonical field. All three files
  report zero unmapped columns and zero missing required FIELDS. Blanks in v1
  are row-level, never column-level: the column is always there.
- CONVERSION. Ground truth is recorded in canonical units (lb, inches,
  units per month) from the clean values BEFORE messiness is injected into
  the source files. Every source then states its measurements in something
  else. A conversion error therefore does not hide, it surfaces as a wrong
  tier, which is the only reason a tier metric can stand in for a conversion
  test.
- BOUNDARY MATH. Fifteen hand-chosen weight and length pairs sit against the
  tier lines, injected once per vendor. They exercise the 5 percent margin in
  classifier.classify_tier and the review routing that hangs off it.

What v1 does NOT gate is judgment under ambiguity. Nothing in it is a trap in
the EVALS.md sense: there is no case whose correct answer is abstention,
because at v1 the system had no way to abstain for a reason other than a
missing field. That is what v2 and v3 exist for.

## Structure

```
eval/incoming/eval_vendorD.xlsx   70 rows, xlsx, metric, blanks in a required
                                  field, monthly volume
eval/incoming/eval_vendorE.csv    60 rows, csv, imperial but stating no unit
                                  anywhere, yearly volume
eval/incoming/eval_wmsF.csv       55 rows, csv, coded headers, mm dimensions,
                                  weekly volume
eval/answer_key.csv               185 rows, one per SKU
eval/FROZEN_MANIFEST.json         4 hashes: three sources plus the key
eval_build.py                     writes ONLY under eval/; seeded random,
                                  seed 7, distinct from synth_data.py's 42 so
                                  the set is genuinely held out
```

Three files because the mapping claim is a claim about conventions, and one
file can only hold one convention. The count of files is the size of the
claim.

## The three sources, exactly as frozen

Every header below is the literal string in the frozen file. The conversions
and unit provenance are what extractor.py reports when run against it.

### eval_vendorD.xlsx, 70 rows

`Item Code`, `Material Description`, `Net Weight (kg)`, `Length (cm)`,
`Width (cm)`, `Height (cm)`, `Pcs per Carton`, `Monthly Demand`, `Climate`,
`UN Class`

- Conversions applied: kg to lb, and cm to in on all three dimensions.
- Unit provenance: weight, all three dimensions and volume all DECLARED.
  Every unit is stated in a parenthesis, so nothing here is assumed.
- 8 of the 70 rows carry a blank `Net Weight (kg)`. These are the only
  expected_blocked records in the whole set: DDD-2012, DDD-2021, DDD-2024,
  DDD-2037, DDD-2040, DDD-2054, DDD-2057, DDD-2058.
- 20 of its records are near-boundary by truth.

### eval_vendorE.csv, 60 rows

`PART NO`, `ITEM NAME`, `UNIT WT`, `L`, `W`, `H`, `YEARLY VOLUME`,
`HAZ FLAG`

- Conversions applied: annual to monthly. The measurements need none: they
  are already in lb and inches.
- Unit provenance: weight and all three dimensions ASSUMED, volume DECLARED.
  `UNIT WT` and bare `L`, `W`, `H` state no unit anywhere in the file. The
  values happen to be imperial, and nothing in the file says so.
- This is the file that makes v1's unit-assumption number large: all 60 rows
  are flagged, on four fields each.
- 17 of its records are near-boundary by truth.

### eval_wmsF.csv, 55 rows

`MATERIAL`, `PROD_DESC`, `WGT`, `LENGTH_MM`, `WIDTH_MM`, `HEIGHT_MM`,
`CASE QTY`, `UNITS PER WEEK`, `TEMP ZONE`

- Conversions applied: mm to in on all three dimensions, weekly to monthly.
- Unit provenance: weight ASSUMED, dimensions DECLARED, volume DECLARED. The
  `_MM` suffix is unit evidence; a bare `WGT` is not.
- All 55 rows are flagged on the one assumed field, weight.
- 16 of its records are near-boundary by truth.

Together E and F account for exactly 115 of the 185 records carrying at least
one `unit_assumed:` flag: 60 from E on four fields each, 55 from F on weight
alone. D contributes none. That is the whole of the 62.2 percent figure in the
report, and it is a property of the SOURCES rather than of the classifier.

## Answer key schema

sku_id, true_weight_lb, true_tier, true_near_boundary, true_monthly,
expected_blocked

Six columns, and there is no expected_action among them. v1's key is
OUTCOME-shaped: it says which tier is right. v2 and v3 keys are
BEHAVIOR-shaped: they say which action is right, and they introduced the
expected_action vocabulary (classify, flag, block, surface_conflict,
surface_readings) that v1 has no column for. The difference is not an
oversight in v1, it is the reason v1 cannot grade abstention and later sets
can.

## Set totals, as frozen

| quantity | value |
|---|---|
| records | 185 |
| near-boundary by truth | 53 |
| expected_blocked | 8 |
| graded tail, near-boundary and not blocked | 51 |

Tier distribution in the key:

| tier | records |
|---|---|
| Extra-Large | 88 |
| Large Bulky | 55 |
| Heavy Standard | 16 |
| Large Standard | 12 |
| Small Bulky | 11 |
| Small Standard | 3 |

The distribution is lopsided because the dimensions are drawn at random and
length-plus-girth reaches the Extra-Large threshold easily. v1 is a volume
set, not a balanced one, and a per-tier accuracy claim is not something it can
support.

## Boundary cases: what was injected, and what landed

Fifteen (weight_lb, length_in) pairs, each injected once per vendor for 45
records in total. Width and height are set to 0.5 and 0.3 of the length so the
pair is the only thing under control:

| lines the pair sits against | pairs |
|---|---|
| 1 lb and 14 in, the Small Standard lines | (0.97, 13.6), (1.02, 13.8), (0.99, 14.2) |
| 20 lb and 18 in, the Large Standard lines | (19.5, 17.4), (20.3, 17.7), (19.9, 18.3) |
| 50 lb and 24 in, the Heavy Standard lines | (49.2, 23.4), (50.6, 23.9), (49.9, 24.4) |
| 50 lb and 60 in, the Small Bulky lines | (47.5, 59.0), (47.5, 61.2), (48.5, 59.8) |
| 150 lb, the Large Bulky weight line | (146.0, 99.0), (151.5, 101.0), (149.5, 100.5) |

Every pair in the first four rows is within 5 percent of both lines named.
The fifth row is the weight line only: 99.0, 101.0 and 100.5 inches sit
between 6 and 9 percent below the 108 inch Large Bulky line, outside the
margin.

Of those 45 injected records, 33 are near-boundary by truth. A further 20
records land near-boundary from the random draw alone. 53 total, of which 2
are also blocked, which is where the graded tail of 51 comes from.

The 12 injected records that are NOT near-boundary are the honest part of this
section. They are four pairs across the three vendors: (47.5, 59.0),
(48.5, 59.8), (146.0, 99.0) and (149.5, 100.5). A pair fixes weight and
length, but the tier that binds is whichever of weight, longest side and
length-plus-girth fires first, and length-plus-girth is derived from the width
and height the pair does not control. All twelve are promoted past their
intended tier by it:

- (47.5, 59.0) and (48.5, 59.8) reach length-plus-girth of 153.4 and 155.4,
  18 and 20 percent over Small Bulky's 130 cap, so they land in Large Bulky
  whose own lines are 150 lb and 108 in. Nothing they carry is near either.
- (146.0, 99.0) and (149.5, 100.5) reach 257.4 and 261.1, 56 and 58 percent
  over Large Bulky's 165 cap, so they land in Extra-Large, which has no caps
  at all and therefore no lines to be near.

classify_tier reports all twelve as clear of all boundaries, correctly. v1 was
built by injection and then measured; it was not purity-controlled the way
v3's cases are, and the counts above are what classify_tier says rather than
what eval_build.py intended. Read the trap-purity rule in eval_v3_spec.md as
the correction that experience produced, not as a rule v1 was held to.

## The tail-reporting principle

The headline is never one number. Overall tier accuracy and NEAR-BOUNDARY
tier accuracy are printed side by side on every run, always, plus the clear
subset for contrast. A model that is perfect overall and weak on the tail is
not safe, it is lucky, and one number cannot tell those apart.

The tail is defined by TRUTH, not by the agent's own flag. Scoring the subset
the agent chose to call near-boundary would let a change shrink the tail and
raise the tail score in the same move.

The tail carries its own floor rather than being averaged into the overall
number. It sits at 0.90 where overall sits at 0.95, because with n=51 a single
miss costs 2 percentage points on the tail against 0.6 overall, and a floor
that a single miss breaks is a floor that gets lowered instead of held.

## Metrics and floors

GATING, all four unchanged since the set was frozen:

- tier_accuracy_overall: tier correct on records the key expects classified,
  floor 0.95
- tier_accuracy_near_boundary: the same, on the truth-defined tail,
  floor 0.90
- boundary_flag_recall: of truly near-boundary records, the fraction the
  agent routed to review. The safety metric, floor 0.95
- blocked_correctness: agreement between expected_blocked and the agent's
  blocked, floor 0.95

REPORTED, NOT GATING. Each is a number the report needs in order to be read
honestly, and none is a target:

- coverage: the fraction of key records that came out with a tier. It reads
  95.7 percent, which is 177 of 185, and the 8 absent tiers are exactly the 8
  blank-weight rows. It measures tier PRESENCE, not record presence: all 185
  records appear in the staged output, and the blocked ones appear without a
  tier, which is the correct behaviour rather than a coverage loss.
- tier_accuracy_clear: the non-tail subset, for contrast against the tail.
- false_flag_rate (BOUNDARY): of truly clear records, the fraction flagged
  near-boundary. The noise number that must stay near zero.
- unit_assumption_flag_rate: the fraction carrying a `unit_assumed:` flag.
  Expected HIGH here, and separate from false_flag_rate on purpose. See the
  noise split in EVALS.md.

## What v1 deliberately does not measure

- ABSTENTION UNDER AMBIGUITY. No case in v1 has abstention as its correct
  answer. v2 families a and b and v3 families d and e exist because v1
  structurally cannot ask that question.
- CONFLICTS. v1 has 185 distinct SKUs and no duplicates, so nothing in it can
  disagree with anything else. v2 family c covers that.
- THE VELOCITY BAND. The key records true_monthly but no true band, and the
  harness never scores one. Fast, Medium and Slow are cut at the 0.67 and
  0.33 quantiles of whatever batch is being processed, so the band is a
  property of the batch and not of the record. There is nothing stable in a
  frozen file to grade it against, and inventing absolute cuts to make it
  gradeable would grade the fixture rather than the system.
- CONFIDENCE CALIBRATION. Confidence is emitted and capped but never scored
  against an expected value.

## Process rules

- v1 is frozen under the CLAUDE.md rule. It is byte-frozen and untouchable:
  every later set is additive, and v2 and v3 both say so in their own specs.
- The manifest covers the three sources and the answer key. It DETECTS an
  edit; branch protection on main is what PREVENTS the one move that would
  defeat it. Neither layer is sufficient alone.
- eval_build.py stays in the repo and stays runnable, seeded at 7, so
  regenerating and re-verifying the manifest is available as a check that the
  frozen bytes are the bytes the builder produces.
- Runner output under eval/staged/ and eval/staged_graph/ is derived, not
  frozen, and stays untracked. The eval record store is a throwaway fixture
  removed each run.
