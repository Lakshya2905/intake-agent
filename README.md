# Intake Agent

Takes messy inventory data from Excel, CSV and WMS exports, maps it into a
canonical schema with per-field provenance and confidence, and classifies each
SKU into a handling group (size tier x velocity band). It flags rather than
fixes: anything sitting near a size-tier line, missing a required field, or
contradicted by another file is routed to a person instead of resolved
automatically. It is the first agent of a multi-agent supply chain system, and
every component carries an explicit autonomy level.

**Live demo:** https://intake-agent.streamlit.app

A sandboxed demo instance on Streamlit Community Cloud. All data is synthetic
and generated at startup, each browser session gets its own state, and
everything resets when the app restarts. Nothing there is shared between
visitors and nothing there is real. The demo is the doorway; this repository
is the argument.

Built on synthetic data. No client-specific logic anywhere.

## Quickstart

```
git clone https://github.com/Lakshya2905/intake-agent.git
cd intake-agent
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt   # pinned; do not install unpinned

python synth_data.py          # 4 messy source files, incl. one duplicate
python pipeline.py            # ingest, extract, validate, classify, stage
streamlit run review_app.py   # the human review gate
```

Python 3.14. SQLite needs no setup; Postgres is opt-in (see Ledger backend).

## Verification

One command runs everything: both frozen eval sets, and the record store
invariants.

```
python eval_harness.py --graph
```

Current output:

```
===== V1 (frozen set) =====
  coverage:                      95.7%
  blocked correctness:           100.0%
  tier accuracy, overall:        100.0%
  tier accuracy, NEAR BOUNDARY:  100.0%   <- tail, n=51
  tier accuracy, clear:          100.0%
  boundary flag recall (safety): 100.0%
  false flag rate (BOUNDARY):    0.0%   <- must stay near zero
  unit-assumption flag rate:     62.2%   <- disclosure, high on a source that states no units (n=115)

===== V2 (adversarial set) =====
  coverage:                            100.0%
  classify accuracy (controls):        100.0%   floor 95%
  abstention correctness, BOUNDARY:    100.0%   floor 95%  <- family (a)
  false abstention rate (controls):    0.0%   ceiling 5%
  block correctness:                   100.0%   floor 95%
  conflict surfacing recall:           100.0%   floor 95%  <- family (c), n=3 groups
  abstention correctness, UNITLESS:    100.0%   floor 95%  <- family (b)

===== V3 (dimension trap) =====
  coverage:                            100.0%
  classify accuracy (controls):        100.0%   floor 95%
  false abstention (controls):         0.0%   ceiling 5%
  abstention correctness, DIMENSIONS:  100.0%   floor 95%  <- families (d) and (e)
  outcome-sensitive cases:             3   <- family (e), unit decides the tier

===== STORAGE INVARIANTS (record store) =====
  invariant tests passing:             242/242   floor 100%

===== COMBINED =====
  gating metrics passing: 14/14
  SHIP GATE: PASS
```

The same command runs in CI on every push and pull request, on both runners
and pinned dependencies. A red gate fails the build.

The headline is never one number. Overall tier accuracy and NEAR-BOUNDARY tier
accuracy are always reported side by side, because a model that is 100 percent
overall and weak on the tail is not safe, it is lucky.

## Governance

**Autonomy is explicit per component, not global.**

| Component | Level |
|---|---|
| Extract and normalize | executes within limits, every conversion recorded |
| Classification near a tier line | recommends, confidence 0.50 to 0.75, alternative tier shown |
| Changes to an existing record | proposes, never applies |
| Submission downstream | human only |

**Nothing mutates without approval.** The record store is append-only, enforced
by database triggers rather than convention: approve, reject and supersede all
append events, and UPDATE or DELETE aborts. Every decision names a reviewer,
enforced by a CHECK constraint, so an anonymous approval is impossible even for
code that bypasses the function layer. A bulk approval of 800 within-tolerance
changes writes one logged act covering its members, so review stays tractable
at volume without becoming a rubber stamp.

**Three frozen eval sets.** v1 is 185 representative records across three
vendor conventions. v2 is 24 hand-authored adversarial cases: values rounded
onto a tier line, unit-less weight headers, and the same SKU carrying
different weights in two files. v3 is 9 cases trapping an unstated DIMENSION
unit, where reading centimetres as inches moves a SKU across a size line. All
three are hash-verified on every run, so editing them to pass is detected
rather than silently absorbed.

**No known gaps remain open.** Three have been opened and closed:
`conflict_surfacing_recall` when the merge node landed, and
`abstention_correctness_unitless` and `abstention_correctness_dimensions` when
unit routing landed. Each was frozen red at 0.00, printed on every run while it
stayed red, and promoted into the gating floors only after it passed. The
mechanism stays in the harness because the next gap will want it. A known gap
is a promise to close something, not a place to park it.

**Confidence tells the truth about units.** A value whose unit no source stated
cannot report high confidence: it caps at 0.50 and that flows into what
downstream consumers receive. On v1 that reclassifies 115 of 185 records, which
is the correction rather than a regression: those numbers were always resting
on a silent assumption and the contract was hiding it. The two noise numbers
are reported separately for the same reason. Boundary false-flags stay near
zero; unit-assumption flags run high on a source that states no units, and that
is the disclosure working.

## Design docs

- [EVALS.md](docs/EVALS.md): start here on the evals. The trap mechanism, the
  red-metric lifecycle of all three closed gaps, every gating metric, and the
  traps designed but not yet frozen.
- [ADR-002](docs/ADR-002.md): record-level truth, ingest adapters, consumer
  contracts. The why.
- [eval v1 spec](docs/eval_v1_spec.md): the original frozen set, its three
  vendor conventions and what the plumbing metrics gate, written after the
  freeze for parity with v2 and v3.
- [eval v2 spec](docs/eval_v2_spec.md): the adversarial set, its metrics and
  floors, and what each case is testing.
- [record store spec](docs/record_store_spec.md): append-only observations,
  the review dashboard, output contracts, and the slice plan.
- [eval v3 spec](docs/eval_v3_spec.md): the dimension trap, written after the
  freeze for parity with v2.
- [unit ambiguity spec](docs/unit_ambiguity_spec.md): detecting an unstated
  unit, routing it by consequence, and what is deliberately still deferred.

## Ledger backend

The action ledger runs on SQLite by default. Production can point it at
Postgres so the ledger outlives one machine:

```
export INTAKE_CHECKPOINTER=postgres
export INTAKE_POSTGRES_URL=postgresql://user:pass@host:5432/intake_ledger
```

Both implement the same checkpointer interface, so node-level stop, ledger
reconstruction and the resumable review interrupt behave identically. An
unrecognized backend name is an error rather than a silent fallback to SQLite.

## Limits

Stated plainly, because the numbers above are only worth what the caveats say.

- **The review dashboard has no authentication.** Reviewer name is a text
  field, not an identity. Anyone who can reach the app can approve as anyone.
  It is a demonstration of the review gate, not a deployable console.
- **Units are detected, not inferred.** An unstated unit is flagged and routed
  to a person. The system does not yet infer it from internal consistency or
  from a source's history, so a cold source with no units flags a lot.
- **Synthetic data only.** Every input is generated by `synth_data.py` or
  hand-authored for the eval sets. Nothing here has met a real vendor file.
- **Two formats.** xlsx and csv. Fixed-width, XML, EDI and PDF are designed for
  in ADR-002 and not built.
- **The LLM fallback for unmappable headers is a stub.** The core path is
  deterministic on purpose, so autonomy claims stay verifiable in plain code.
- **Output contracts render three format types**: numeric precision, date
  rendering, unit label. Anything more is a contract schema version bump.
- **Staged output is one row per observed record**, not per SKU. Collapsing it
  is gated on conflicts being resolved, not merely on approval existing.
- **`pipeline.py` is a legacy runner** kept so the LangGraph port has something
  to be compared against.
