# Unit Ambiguity Specification (APPROVED)

Decisions made by Lakshya, August 2026. This is the spec of record for closing
the last known gap: abstention_correctness_unitless, frozen at baseline 0.00
at the v2 freeze. Build exactly this; propose deviations before making them.
Companion docs: eval_v2_spec.md (the trap this must spring), CLAUDE.md
(abstention beats a defended guess), record_store_spec.md (provenance shapes).

## The defect being fixed

A measurement column with no unit evidence (bare "WGT") is silently assumed to
be in canonical units and classified at high confidence. Confidence currently
measures header-match quality, not whether the value's meaning is knowable.
The system has no way to represent "I do not know the unit." The v2 eval
proved it: family (b) cases classify at 0.99 confidence, metric at 0.00.

## The principle

The fix does not make the system better at guessing units. It makes the
system honest about when it is guessing, and escalates exactly when the guess
would change the answer. Abstention beats a defended guess; humans get the
cases where judgment lives.

## Step 1: Detection

During extraction, every measurement field mapping records unit provenance:
- declared: the header or context carries unit evidence ("(kg)", "weight lb",
  "_mm" suffix, etc., the existing UNIT_CONVERSIONS detection)
- assumed: no unit evidence anywhere; canonical units were assumed
This lands in the observation's provenance (new column or extension of
conversion_applied), mirroring effective_at_source's declared vs assumed
shape. The assumption becomes data.

## Step 2: Evidence hierarchy (inference is not guessing)

Before an assumption stands bare, the extractor consults evidence, in order:

1. Per-source memory (strongest): a reviewer-confirmed unit convention for
   this source, learned from prior decisions (see Step 6). If present, unit
   provenance becomes inferred_source_convention and normal confidence
   applies.
2. Internal consistency: if the same file carries case weight and
   units-per-case (or equivalent cross-checkable fields), test which unit
   reading makes the arithmetic cohere. A reading that coheres within a
   config tolerance upgrades provenance to inferred_internal.
3. Cross-field plausibility: with dimensions present, test each candidate
   unit reading against a density/size plausibility band (config, generous,
   designed to rule out absurdity rather than to pick winners). If exactly
   one reading is plausible, provenance becomes inferred_plausibility. If
   both or neither are plausible, no inference; the assumption stands.

All inference thresholds and bands live in config (units.yaml), not code.
Inference results are recorded with what evidence supported them.

## Step 3: Confidence must tell the truth

An assumed unit caps the field's mapping confidence at a config value
(provisional: 0.50). Inferred provenance caps higher (provisional: 0.80 for
inferred_plausibility, 0.90 for inferred_internal; inferred_source_convention
uncapped). Caps flow into min_confidence, so a record built on an assumed
unit honestly reads as shaky end to end. Confidence stops meaning "I
recognized the column" and starts meaning "I know what this value means."

## Step 4: Routing by consequence

Ambiguity is dangerous only when the candidate readings disagree about the
outcome. For each assumed-unit measurement, compute the classification under
each plausible reading (canonical as-is, and the converted alternative(s),
kg/lb for weight, cm/mm/in for dimensions):

- All readings land in the same tier: flag, low severity, bulk-confirmable.
  Card states the assumption and that the outcome is insensitive to it.
- Readings straddle a tier line: individual review, rendered like a conflict
  card: "as lb: Large Standard / as kg: Heavy Standard", reviewer picks the
  unit with a reason code. Never auto-resolved.
- No evidence, and the reviewer cannot know either: the reviewer's card
  offers "needs customer follow-up", which blocks the record, because
  sometimes the only honest answer is asking the customer.

Never confidently classify an assumed-unit value. AUTO-OK is unreachable for
unit_assumed fields by construction, not by threshold tuning.

## Step 5: Acceptance

- abstention_correctness_unitless moves from 0.00 baseline to at least its
  provisional floor 0.95 on both runners: family (b) principle cases (1-3
  range, same tier either way) are flagged not AUTO-OK; danger cases
  (tier-straddling) reach individual review with both readings shown.
- On landing, the metric is promoted out of KNOWN GAPS into the gating
  floors, and its baseline line leaves the report, exactly as
  conflict_surfacing_recall was promoted.
- Every other gating metric unchanged. In particular false_abstention_rate
  stays within its ceiling: explicit-unit controls must not start flagging.
  Honesty about ignorance must not become anxiety about knowledge.
- v1 and v2 frozen sets untouched, as always.

## Step 6: The learning loop (per-source memory)

When a reviewer resolves a unit question (picks kg on a conflict-style card),
the decision is recorded with a reason code and becomes a candidate source
convention. Rule, mirroring earned autonomy: after N consistent confirmations
for the same source and field class (config, provisional N=3) with zero
contradictions, the convention auto-applies as inferred_source_convention,
surfaced in provenance, revocable by any contradicting decision (which drops
the source back to assumed and flags the discrepancy). Conventions are
per-source data, stored in the record store or alongside it, never global.

## Deferred, with reasons (recorded 2026-08-03)

Steps 1, 3, 4 and 5 are built. Steps 2 and 6 are deferred, not abandoned, and
each waits on something that does not exist yet rather than on appetite.

STEP 2, THE EVIDENCE HIERARCHY. Internal consistency needs cross-checkable
fields: case weight against units-per-case. Measured across every frozen set,
case_weight_lb is absent from all three v1 files and from v2 and v3. The rule
therefore cannot fire against anything currently frozen, so building it would
ship untested code guarded by no case. It waits on its own fixtures: a v4 trap
carrying case weight and units-per-case, frozen red the way v2 and v3 were,
so the rule has something to be right about before it exists.

Cross-field plausibility has the same shape. The bands in units.yaml are
provisional and generous by design, and calibrating them against three
hand-authored sets would fit the bands to the fixtures rather than to reality.

STEP 6, THE LEARNING LOOP. Per-source conventions are meant to be DERIVED from
a stream of reviewer unit decisions: N consistent confirmations for a source
and field class, zero contradictions. No such stream exists. Every unit
decision in the system today was made by a seed script or a test. Building the
learner now would mean inventing the decisions it learns from, which is the
one thing this spec forbids everywhere else. It waits on organic review
traffic.

Both remain specified above. Neither is started.

## Out of scope

- OCR, PDFs, new adapters, EDI. Tabular sources only.
- Currency or monetary unit inference (monetary stays zero tolerance; no
  monetary fields exist yet).
- Changing the frozen eval sets. The trap stays exactly as frozen; the
  system comes to it.
- Global unit defaults ("assume US customers use lb"): conventions are
  earned per source or not at all.

## Process rules

- Propose the implementation plan before code: where detection lands in
  extractor.py, the confidence-cap mechanics, the routing integration with
  severity.py and the review UI, the units.yaml shape, and the per-source
  convention storage. Flag anything in this spec that contradicts the code
  reality, as with the two-table deviation.
- Branch, PR, gate green, merge. The gate includes the promoted metric only
  after it passes; do not pre-promote.
- All thresholds provisional and in config; calibration is data's job later.
