# Document Intake Agent (v1, synthetic)

Generic agent that takes messy inventory data from Excel, CSV, and WMS exports,
maps it into a canonical schema, classifies SKUs into handling groups
(size tier x velocity band), and stages everything for human review before
anything is submitted downstream.

Built on synthetic data. No client-specific logic anywhere.

## Run it

```
pip install -r requirements-langgraph.txt   # pinned; do not install unpinned
python synth_data.py      # generates 4 messy source files (incl. one duplicate)
python pipeline.py        # ingest -> dedupe -> extract -> validate -> classify -> stage
streamlit run review_app.py   # the human review gate
```

### Ledger backend

The action ledger (the LangGraph checkpointer) runs on SQLite by default, which
is what dev, the demos and the eval harness use. Nothing needs configuring to
work that way. Production can point it at Postgres instead, so the ledger
outlives any one machine:

```
export INTAKE_CHECKPOINTER=postgres
export INTAKE_POSTGRES_URL=postgresql://user:pass@host:5432/intake_ledger
```

Both backends implement the same checkpointer interface, so node-level stop,
ledger reconstruction and the resumable review interrupt behave identically.
`INTAKE_LEDGER_DB` overrides the SQLite path. An unrecognized backend name is
an error rather than a silent fallback to SQLite, because a production run
quietly writing its ledger to a local file is worse than a crash.

## What each file is

| File | Pipeline stages | What it does |
|---|---|---|
| schema.py | - | Canonical fields, header synonyms, unit conversions |
| synth_data.py | - | Three vendors, three conventions, near-boundary SKUs planted |
| extractor.py | 3 | Fuzzy header mapping with confidence per column, unit normalization (kg/cm/mm/annual/weekly to lb/in/monthly) |
| classifier.py | 4-5 (logic) | Validation (flag, never fix) + tier classification with boundary detection + velocity bands |
| pipeline.py | 1-5 | Orchestrates, dedupes by file hash, stages output, writes JSON audit log |
| review_app.py | 6-9 | Review queue sorted by confidence, override with reason codes (Learn signal), submit gate with approver + timestamp |

## Autonomy levels, made explicit

- Extract and normalize: **executes within limits** (deterministic, every conversion noted)
- Classification near tier boundaries: **recommends** (confidence 0.50-0.75, human decides, alt tier shown)
- Submission: **human only** (v1 constraint, non-negotiable)
- Path to more: override log accumulates track record; a confidence threshold dial
  is the phase 2 mechanism, enabled only after accuracy is proven

## Demo results (synthetic run)

210 records from 3 files, 1 duplicate caught and dropped, 100% of headers mapped
across three naming conventions with zero shared columns names, all unit systems
converted, 50 records routed to review (planted boundary cases all caught),
10 blocked on missing required fields.

## Deliberate design choices

- Classification logic lives in plain testable functions, not prompts, so the
  autonomy claims are verifiable
- Validation flags, never fixes
- Unreadable files go to an exception log, never vanish
- Every override requires a reason code and becomes training signal
- LLM fallback for unmappable headers is stubbed (extractor.py), off the core path
