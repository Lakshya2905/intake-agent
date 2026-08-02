# Record Store Specification (APPROVED)

Decisions made by Lakshya, August 2026. This is the spec of record for ADR-002
Decision 1 (record-level truth). Build exactly this; propose deviations before
making them. Companion docs: ADR-002 (the why), eval_v2_spec.md (the
acceptance measurement).

## The one rule everything else follows from

NOTHING MUTATES A RECORD WITHOUT HUMAN APPROVAL. There is no auto-supersession
path anywhere in the system. Every change to an existing field, whether it
looks like a revision, a routine refresh, or a disagreement, becomes a flagged
PROPOSED CHANGE that a human approves or rejects on the dashboard. Because no
automatic path exists, no escalation override is needed: there is nothing to
escalate past.

First-time observation of a field (no existing value) follows the normal
staging flow and batch approval, as today. This spec governs changes to
fields that already have an approved value.

## Classification of incoming changes (severity, not routing)

All proposed changes enter the same approval queue. Severity controls how they
can be approved, never whether approval happens.

1. LOW severity, bulk-approvable: physical measurement fields (weight,
   dimensions) where the delta is within tolerance.
   Provisional tolerance: within 2 percent of current value or 0.1 lb / 0.1 in
   absolute, whichever is larger. Tolerances are config, not code, and get
   calibrated with real data. Tolerance controls BULK-APPROVABILITY ONLY.
2. INDIVIDUAL review, high severity:
   - Any change to a monetary field, regardless of size. Zero tolerance,
     never bulk-approvable, always its own card.
   - Any physical change outside tolerance.
   - Any change that flips the size tier or handling group (computed and
     shown on the card: current tier vs proposed tier).
3. CONFLICTS (multiple sources disagreeing, including two files in the same
   session): same machinery, rendered as one card per SKU-field showing ALL
   observed values with their sources, never one flag per file pair. No
   redundant cards.

## Ordering and dates

- Content decides everything. Filenames are noise and are never used as
  evidence of intent or ordering.
- Ordering comes from a data date: an "as of" date column in the file when
  present; otherwise FILE MODIFIED TIME as fallback, recorded in provenance
  as assumed rather than declared.
- The observation schema carries both: observed_at (when we ingested) and
  effective_at (the data date, with its source: declared or assumed-mtime).

## Storage schema (SQLite, data/records.db)

observations (append-only, nothing ever deleted):
  sku_id, field, value, source_file, source_cell, conversion_applied,
  confidence, observed_at, effective_at, effective_at_source
  (declared | assumed_mtime), status (proposed | approved | rejected |
  superseded), decided_by, decided_at, reason_code, batch_id

Current record = view: latest APPROVED observation per sku_id and field.
A proposed change = an observation in status proposed targeting a field that
already has an approved value.
A conflict = two or more proposed observations for the same sku_id and field
within the open queue, or a proposed value disagreeing with another live
proposal. One card per sku_id-field regardless of how many sources.

## Dashboard (grows out of review_app.py)

Three views, one app:
1. FLAGS QUEUE: open proposed changes grouped for sane volume. A clean
   monthly refresh renders as one group card, e.g. "vendorD refresh:
   800 fields within tolerance (bulk-approve), 12 outside tolerance
   (individual), 3 monetary (individual)". Bulk approve applies only to the
   within-tolerance group and logs one approval event covering its members.
2. CHANGE HISTORY: per SKU, per field, the full timeline of values with
   source, dates, decider, and reason code. Superseded values visible
   forever.
3. APPROVALS: the existing batch approval flow for first-time records,
   unchanged in spirit; approval resumes the graph thread as today.

Every approval and rejection requires a named reviewer; rejections and
overrides require a reason code; all decisions feed the override log as
training signal.

## Graph placement and migration

- New MERGE node between extract and validate. Extract emits observations;
  merge writes them to the store, computes proposed-change and conflict
  status, and materializes current records for validate and classify.
- The materializer EMITS today's staged_review.csv format unchanged during
  transition, so both frozen eval sets stay green throughout the build.
- The submitter continues to be the single write path to downstream, behind
  the human gate. Downstream consumers read approved current records only.

## Acceptance

- conflict_surfacing_recall (eval v2, family c) moves from 0.00 baseline to
  at least 0.95, with every other gating metric unchanged. That metric is
  the done-condition for this spec.
- No new path allows any record mutation without an approval event attached.
- The eval harness continues to pass on both runners at every commit.

## Out of scope for this build

- Unit-ambiguity detection (eval v2 family b): separate future work, its own
  design pass. The store's honest-uncertainty shape (assumed vs declared)
  is designed to make it cheap later, but it is not built here.
- New adapters, consumer contract registration, Postgres record store.
  SQLite now; the store sits behind plain functions so the backend can
  change later without touching policy.
