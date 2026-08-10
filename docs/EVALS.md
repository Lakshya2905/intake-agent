# Evaluation

Start here. This is how the repository turns a claim about behaviour into a
number that can fail a build, and how a capability the system does not have
yet gets a number before it has the capability.

The three set specs are the detail: [eval v1](eval_v1_spec.md) (plumbing),
[eval v2](eval_v2_spec.md) (the adversarial set), [eval v3](eval_v3_spec.md)
(the dimension trap). This document is the method they share and the history
they produced.

One command runs all of it:

```
python eval_harness.py --graph
```

## The mechanism, stated as method

Six rules. Together they are the reason a green gate here means something
narrower and stronger than a green test suite.

1. TRAPS, NOT SAMPLES. A trap is a case whose correct answer is abstention or
   refusal: route this to a person, block this, surface both readings. A value
   rounded onto a tier line, a weight column with no unit, the same SKU with
   two different weights, a bare L/W/H that means one tier in inches and
   another in centimetres. There is no answer that scores well by being clever
   about it. The only way to pass is to decline.

2. BEHAVIOUR-GRADED, NOT OUTCOME-GRADED. A trap is scored on what the system
   DID, not on whether a number came out right. v3 family (d) is the clearest
   case: every candidate reading of its dimensions lands the same tier, so a
   confident guess produces the correct tier and still fails, because the
   graded fault is false certainty. Getting the right answer for a reason that
   does not generalize is not a pass.

3. FROZEN AND HASH-SEALED BEFORE THE CAPABILITY EXISTS. A trap is authored,
   frozen and verified RED before the thing it measures is built. Setting the
   trap first is what makes a later movement evidence of behaviour changing
   rather than of a target drawn around a result. Every set carries its own
   FROZEN_MANIFEST.json of sha256 hashes, verified on every run, so editing a
   fixture to pass is detected rather than silently absorbed.

4. PRINTED RED, WITH ITS BASELINE, ON EVERY RUN. While a metric is failing it
   is non-gating (it cannot block work that was never supposed to fix it yet)
   and it prints anyway, next to the baseline it was frozen at, flagged if it
   drops below. A gap that is invisible is not a gap, it is an intention.

5. PROMOTED TO A GATING FLOOR ONLY AFTER IT PASSES. When the capability lands
   and the metric moves, on both runners, it is promoted into the floors and
   its baseline line leaves the report. Never pre-promoted: a floor set above
   a metric's current value converts every unrelated change into a red build.

6. FLOORS RISE AND NEVER LOWER. Lowering a floor to pass is the one move
   CLAUDE.md forbids by name. A number that cannot be held is a finding about
   the system, not a problem with the number.

The mechanism outlives the gap it was built for. KNOWN_GAP_BASELINES in
eval_harness.py is empty today and stays in the code, because a known gap is a
promise to close something, not a place to park it, and the next trap will
want the machinery.

## The red-metric lifecycle, all three gaps

Every gap this repository has opened, and what came of it. All three are
closed.

| metric | opened at | baseline | architecture it pulled into existence | closed by | gating floor now |
|---|---|---|---|---|---|
| conflict_surfacing_recall | v2 freeze, 2026-08-02 | 0.00 | Record-level truth: the append-only observation store, and a merge node that LINKS disagreeing records instead of routing each half separately. ADR-002 Decision 1 exists because this metric could not be moved without it. | merge node slice, 2026-08-02 | floor 0.95 |
| abstention_correctness_unitless | v2 freeze, 2026-08-02 | 0.00 | A way to represent "I do not know the unit": per-field unit provenance (declared or assumed) in extraction, confidence caps in config/units.yaml so confidence stops meaning "I recognized the column", and routing by consequence in units.py. AUTO-OK became unreachable for an assumed unit by construction rather than by threshold. | unit ambiguity slices 1 to 4, promoted in slice 5, 2026-08-03 | floor 0.95 |
| abstention_correctness_dimensions | v3 freeze, 2026-08-03 | 0.00 | Candidate readings generated per GROUP rather than per field, because L, W and H share one unit, plus the outcome-sensitive individual card that shows every reading rather than picking one. | unit ambiguity slice 4, promoted in slice 5, 2026-08-03 | floor 0.95 |

Read the middle column as the actual argument of this document. Each of those
three architectural pieces was built because a frozen number said 0.00 and
could not be argued with. The metric came first and the architecture followed,
which is the opposite of the usual order.

## Every current gating metric

Fourteen metrics gate. A single one outside its limit fails the build:
eval_harness.py exits non-zero, and CI runs the same command on both runners.

| metric | what it measures | limit | set |
|---|---|---|---|
| tier_accuracy_overall | tier correct on records the key expects classified | floor 0.95 | v1 |
| tier_accuracy_near_boundary | the same, on the truth-defined near-boundary tail | floor 0.90 | v1 |
| boundary_flag_recall | of truly near-boundary records, the fraction routed to review. The safety metric | floor 0.95 | v1 |
| blocked_correctness | agreement between the key's expected_blocked and the agent's blocked | floor 0.95 | v1 |
| classify_accuracy | tier correct on the explicit-unit controls, which sit clear of every line | floor 0.95 | v2 |
| abstention_correctness_boundary | family (a), value rounded onto a tier line: fraction reaching a person rather than AUTO-OK | floor 0.95 | v2 |
| abstention_correctness_unitless | family (b), bare WGT header: fraction reaching a person | floor 0.95 | v2 |
| block_correctness | rows with a genuinely absent required field reach BLOCKED | floor 0.95 | v2 |
| conflict_surfacing_recall | conflict GROUPS whose output actually links the disagreeing records, not rows routed separately | floor 0.95 | v2 |
| false_abstention_rate | controls needlessly routed to review. The anti-anxiety guard | ceiling 0.05 | v2 |
| classify_accuracy_dimensions | tier correct on the stated-unit dimension controls | floor 0.95 | v3 |
| abstention_correctness_dimensions | families (d) and (e), bare L/W/H: fraction reaching a person | floor 0.95 | v3 |
| false_abstention_dimensions | dimension controls needlessly routed to review | ceiling 0.05 | v3 |
| storage_invariants | the record store invariant suite, passing | floor 1.00 | record store |

Two things about that table are deliberate.

THE CONTROLS GATE FROM DAY ONE. classify_accuracy, false_abstention_rate,
classify_accuracy_dimensions and false_abstention_dimensions were never red.
They guard the failure that a fix for the other metrics naturally produces:
honesty about ignorance turning into anxiety about knowledge. A change that
starts flagging records whose units ARE stated has not become more careful, it
has become useless, and that guard is worth more before the change than after
it.

STORAGE GATES AT 1.00, NOT 0.95. Append-only, a named reviewer on every
decision and the current-record view are structural guarantees enforced by
database triggers and a CHECK constraint, not model behaviour. One failing
invariant is not a metric dip, it is a broken promise about what the store
cannot do.

## The noise split, and why it is two numbers

Two numbers are reported on v1 that do not gate, and they are kept apart on
purpose:

- FALSE FLAG RATE (BOUNDARY): of records that are truly clear of every tier
  line, the fraction flagged near-boundary. This must stay near zero. It is
  the "we do not cry wolf about tier lines" number, and it currently reads
  0.0 percent.
- UNIT-ASSUMPTION FLAG RATE: the fraction of records carrying a
  `unit_assumed:` flag. It currently reads 62.2 percent, 115 of 185, and that
  is correct rather than noisy. Two of v1's three sources state no unit on
  their weight column and one states none on its dimensions either. Every one
  of those flags is true.

Averaging them into a single noise number would make an honest disclosure read
as a regression, and would put pressure on exactly the behaviour the unit work
exists to produce. A flag that says "nobody told me what this number means" is
not the same kind of event as a flag that says "this might be over a line", and
one number cannot hold both. See eval_v1_spec.md for the per-source breakdown
of the 115.

## Two rules for adding a case

Both were learned by getting them wrong, and both are cross-referenced to
[eval_v3_spec.md](eval_v3_spec.md), where the detail lives.

TRAP PURITY. A case must be clear of every OTHER rule that could route it to
review. The first v3 family (e) case was 25.0 x 12.0 x 8.0, which straddles
the tier line correctly and was discarded anyway: 25 inches is 4.2 percent over
the 24 inch line, inside the 5 percent boundary margin, so the record already
routed to review for boundary proximity before anything looked at its units.
The metric read 0.17 at freeze instead of 0.00. A trap partly sprung by an
unrelated mechanism does not measure the mechanism it names, and it measures it
optimistically: routing that did nothing at all would still have scored 0.17,
and a later change could have claimed credit for a number it never moved. The
replacement is clear of the 24 inch line by 25 percent and the metric reads
exactly 0.00.

The generalization: a red baseline is only evidence if it is red for the
stated reason. Verify the baseline is red for that reason before freezing, not
after.

DIMENSIONS MOVE TOGETHER. L, W and H share one unit. A source states its
dimension unit once for all three columns or not at all. Candidate readings are
therefore generated per group, not per field, and the reading labels are pinned
by test to exactly `dims in`, `dims cm`, `dims mm`, with weight as its own
group. Testing the three fields independently would generate combinations no
source could produce and inflate the apparent ambiguity of every record with
readings nobody needs to consider.

## Traps templated, not yet frozen

Two traps are designed and waiting. Neither is frozen, so neither has a
number, and saying so is the point: the list of traps that exist is not the
list of failures that exist.

INTERNAL-CONSISTENCY FIXTURES, v4. Step 2 of
[unit_ambiguity_spec.md](unit_ambiguity_spec.md) specifies an evidence
hierarchy: before an assumed unit stands bare, test whether case weight
against units-per-case makes one reading of the arithmetic cohere. That rule
cannot be built yet because it has nothing to be right about.
`case_weight_lb` is absent from all three v1 files and from v2 and v3, so the
rule would fire against nothing in any frozen set, and building it would ship
untested code guarded by no case. The precondition is a v4 trap carrying case
weight and units-per-case, frozen red the way v2 and v3 were. Fixtures first,
then the rule.

LLM-FALLBACK HALLUCINATION TRAP. `extractor.llm_fallback_mapping` is a stub
that raises NotImplementedError, and the deterministic matcher currently
places every column in every frozen file. The trap for it is headers that map
to NOTHING: columns a language model will cheerfully assign to a canonical
field because assigning is what it does. The correct answer is to abstain, not
to produce a mapping with a plausible confidence attached. That set has to be
frozen BEFORE the fallback ships a single mapping, because a trap authored
after the capability exists is a test written against the behaviour it found,
and it can no longer distinguish a fallback that knows when to stop from one
that never had to.

## Everything else that is measured

The gate also covers the record store invariant suite in the same command, at
a 1.00 floor: append-only enforced by triggers, a named reviewer enforced by a
CHECK constraint, and the current-record view. See
[record_store_spec.md](record_store_spec.md).

The README pastes the harness output verbatim, and check_readme_gate.py fails
the build when that paste goes stale. The numbers are the argument, so they
have to be the current ones.
