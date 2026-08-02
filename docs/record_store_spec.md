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

observations (append-only, nothing ever deleted). Immutable facts:
  id, sku_id, field, value, value_num, source_file, source_cell,
  conversion_applied, confidence, observed_at, effective_at,
  effective_at_source (declared | assumed_mtime), batch_id

observation_events (append-only). Decisions about those facts:
  id, observation_id, status (proposed | approved | rejected | superseded),
  decided_by, decided_at, reason_code, batch_id, note

An observation's current status is its latest event.

Current record = view: latest APPROVED observation per sku_id and field.
A proposed change = an observation in status proposed targeting a field that
already has an approved value.
A conflict = two or more proposed observations for the same sku_id and field
within the open queue, or a proposed value disagreeing with another live
proposal. One card per sku_id-field regardless of how many sources.

### Deviation from the as-approved schema, approved 2026-08-02

As approved, this was one table carrying both the observed fact (value,
source_cell, confidence) and the human decision about it (status, decided_by,
decided_at, reason_code). That contradicted the table's own headline rule:
approving would have to UPDATE the status column of an existing row, which is
the mutation the append-only requirement exists to forbid.

Superseding made it plainer. Under one table, retiring a stale value means
writing a duplicate row of a fact that has not changed, purely to carry a
different status, so the store would restate a measurement in order to record
a decision about it.

Facts and decisions therefore live in separate tables. Both are append-only,
enforced by BEFORE UPDATE and BEFORE DELETE triggers that RAISE(ABORT) on both
tables, so the guarantee holds against code not yet written rather than
resting on convention. The view definitions above are unchanged in meaning:
current record is still the latest approved observation per sku_id and field.

Two columns were added at the same time, both cheap now and requiring a table
rebuild later, since SQLite cannot alter a CHECK constraint in place:
- value_num, the parsed numeric alongside the original text, for the tolerance
  comparisons in the severity rules and for the tier-flip check
- note on events, and batch_id on events as well as observations, so a bulk
  approval is reconstructable as a single act

Two CHECK constraints make the review rules structural rather than advisory:
- every event except proposed carries a non-empty decided_by, so an anonymous
  approval is impossible even for code that bypasses the function layer
- rejections and supersessions carry a non-empty reason_code, matching the
  requirement that overrides always produce training signal

### Decisions outrank dates

Ordering by effective_at governs only which approved observation wins among
candidates. A superseded observation is not a candidate at all. So when a
human supersedes A in favour of B and B carries an EARLIER effective_at, B
becomes current: once a decision exists it governs, and the data date breaks
ties only among observations no one has ruled on. This is intended and is
covered by a test.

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

## Slice plan

1. RECORD STORE (done, commits 30bd17d and 7238b1e). Append-only observations
   and observation_events, the current-record view, effective_at with
   declared / declared_inferred_convention / assumed_mtime provenance, and the
   invariant suite gating inside the harness at floor 1.0.
2. MERGE NODE (done, commit af4ebcf). Extract emits observations, merge writes
   them and computes proposed-change and conflict status, the materializer
   emits today's staged format. conflict_surfacing_recall moves here: it went
   from its 0.00 freeze baseline to 1.00 on both runners and was promoted into
   the gating floors at 0.95.
3. DASHBOARD, three views: flags queue, change history, approvals. Detailed
   below under "Dashboard slice as built".
4. OUTPUT CONTRACTS, submit-side. Specified below. The staged-format question
   deferred out of slice 3 lands here.

### Dashboard slice as built, 2026-08-02

Severity and queue building are plain functions in severity.py and
review_queue.py; review_app.py renders what they return and holds no decision
logic of its own.

ACTS. A bulk approval writes one row in approval_acts and one event per
member, so status stays per observation while the audit trail records a
single decision covering its members. An 800 field clean refresh writes one
act and 1600 events: 800 approvals plus 800 supersessions of the values they
replace. Approving a change supersedes the value it replaces under the same
act and reviewer, so the event log answers why a value stopped being current
without anyone re-deriving it from dates. approval_acts is append-only under
the same triggers as the other tables.

SEVERITY. config/tolerances.yaml, version recorded on the act and on every
event it covers, so a past bulk approval can be read back against the rule
that justified it. Fields carry a class; the class decides whether tolerance
applies. Unclassified fields are reviewed individually: the safe default is
more review, not less. Reason codes are optional ONLY for bulk approval of
within-tolerance changes, which are not overrides; every other decision
requires one.

DORMANT MONETARY RULE. The canonical schema has no monetary field, so the
monetary class ships empty. The rule is kept alive by test rather than by
comment: it is exercised against a synthetic config with a deliberately wide
tolerance, proving a monetary change stays individual at any size, plus a
control proving the wide tolerance really is wide. A test also asserts the
shipped class is present and empty, so adding a monetary field fails loudly
and the activation is deliberate.

OVERRIDE LOG. Derived from the store rather than appended to. The old
hand-written data/staged/override_log.jsonl is renamed once to
override_log.historical.jsonl and never merged: rewriting it to look like it
came from the store would be a fiction. Tier overrides from the review UI are
now recorded as human-sourced observations, so they travel the same
append-only path as everything else.

### Human overrides: kind, basis, invalidation, precedence (approved 2026-08-02)

A reviewer asserting a tier travels the same append-only path as a vendor file
stating a weight, but it is not the same kind of fact, and the difference is
carried in the data rather than in a convention.

KIND. Every observation carries kind: source_derived or human_declared. The
column is NOT NULL and defaults to source_derived, so existing rows backfill
correctly. The CHECK constraint exists on stores created fresh; SQLite cannot
add one to an existing table, so the function layer enforces it in both cases.

BASIS. A human_declared observation must carry a basis snapshot: the
measurement values it was decided against, stored as JSON. Recording one
without a basis raises, because an override with no recorded evidence cannot
be invalidated later and would quietly become permanent.

INVALIDATION. When a change to any basis field is APPROVED, dependent human
tier overrides for that SKU are flagged for re-review. The snapshot decides:
if the approved value equals what the override was decided against, nothing
changed and the override stands. If the basis is missing or unreadable the
override is flagged, because a claim that cannot be checked is not a claim
that passed. Invalidation appends a proposed event carrying reason
basis_changed, so the override goes back in front of a person rather than
being rejected on the machine's authority. A judgement never silently
outlives its evidence, and it is never discarded without a human either.

PRECEDENCE. The materializer applies: a live human override outranks the
computed tier; invalidated or absent, the computed tier wins. Staged output
carries tier_source, so a human judgement and a computed one are never
presented as the same thing. handling_group follows the winning tier. Both
runners apply the rule. Eval runs contain no overrides, so every row reads
tier_source=computed and the frozen metrics are unaffected.

### Change history attribution (2026-08-02) and two gaps it exposed

Every timeline entry carries origin and decision, as a projection of what
observations and observation_events already hold. No schema change was made.

- ORIGIN. source_derived entries name the source file and cell.
  human_declared entries name the review UI.
- DECISION. decided_by, decided_at and reason come from the APPROVING event
  specifically, not the latest one, so an entry that was approved and later
  superseded still shows who approved it. A bulk member shows who clicked,
  the act reference, the member count, and the tolerance config version in
  force.
- FILTERS. By person, matching whoever approved an entry, whoever the act was
  logged against, or whoever last decided on it, so one name finds everything
  a reviewer touched. By source file. By SKU and field.

Two things turned out NOT to be reconstructable. Both are recorded rather
than patched around, and both are asserted by test so they cannot be quietly
forgotten:

1. SOURCE CELL IS NEVER CAPTURED. FIXED 2026-08-02: the extractor now emits
   source_row and a field-to-column map, and record_batch composes
   "COLUMN#rowN" along with the unit conversion applied and the header-match
   confidence. Observations recorded without provenance still render "cell not
   captured", and a test covers both paths. Original finding follows. The observations table has a source_cell
   column and record_observation accepts one, but record_batch writes NULL for
   it, along with conversion_applied and confidence. Nothing in either runner
   supplies them. So origin can name the file but never the cell. Fixing it
   means carrying cell coordinates out of the extractor, which is extractor
   work and is not attempted here. The projection renders "cell not captured"
   rather than a blank that would read as a missing value.
2. THE AUTHOR OF A HUMAN OBSERVATION IS NOT RECORDED. FIXED 2026-08-02:
   observations carry declared_by, required for human_declared and enforced in
   the function layer plus a CHECK on fresh stores. Origin now names the
   author and the decision column names the approver, and a test asserts the
   approver's name does not appear as the author. Original finding follows. The store knows who
   APPROVED a human_declared observation, never who wrote it. The automatic
   proposed event carries decided_by NULL by design. In today's review flow
   the same person does both in one click, so the approver happens to be the
   author, but that is a property of the UI and not of the data: a flow where
   one reviewer proposes and another approves would silently misattribute.
   The projection says "author not recorded" and reports the approver in the
   decision column where it belongs, rather than presenting the approver as
   the author.

### Finding: the staged format cannot collapse yet, and not only because of approval

The plan assumed slice 3 would let the materializer read current_records,
forcing a review of the v2 scorer's join. Probing it showed two blockers, and
the second is structural rather than a matter of sequencing:

1. staged_review.csv is the PRE-approval artifact. It is what a reviewer looks
   at in order to approve. Built from current_records, which is approved-only,
   it emits zero rows: measured at 142 observations and 0 current records for
   the v2 batch.
2. A conflicted SKU has no single value to put in the column. Choosing one is
   the fix the spec forbids. Leaving it empty makes the record read as blocked
   on a missing field, which is false: the value is not missing, it is
   disputed.

So the collapse is gated on conflicts being RESOLVED, not merely on approval
existing, and a per-SKU row shape only becomes meaningful for a consumer
reading approved records. That is output contracts. The scorer join review
moves to slice 4 with the precondition named, and staged_review.csv keeps one
row per observed record until then.

## Graph placement and migration

- New MERGE node between extract and validate. Extract emits observations;
  merge writes them to the store, computes proposed-change and conflict
  status, and materializes current records for validate and classify.
- The materializer EMITS today's staged_review.csv format unchanged during
  transition, so both frozen eval sets stay green throughout the build.
- The submitter continues to be the single write path to downstream, behind
  the human gate. Downstream consumers read approved current records only.

### Merge slice as built, 2026-08-02

- The merge node writes observations and computes conflict status. Nothing is
  approved, so current_records is legitimately EMPTY during a run and the
  materializer cannot read from it yet. The graph keeps flowing the extracted
  rows, annotated with conflict flags, exactly as the transition clause
  allows. Auto-approving to make the store readable would have broken the one
  rule this spec is built on, so it was not done.
- staged_review.csv therefore stays one row per observed record rather than
  one row per current record. Both disagreeing values remain visible and
  neither is chosen. Collapsing to current records belongs to the dashboard
  slice, once approval exists to make a record current, and will need the v2
  scorer's join reviewed at that point.
- Conflicts are scoped to the batch. A value disagreeing with a previously
  APPROVED record is a proposed change, which is a different card and a later
  slice.
- The same merge step was added to pipeline.py. Acceptance requires both
  runners to pass, and a legacy runner that skips the merge stops being a
  comparison.
- effective_at is resolved once per file at ingest, while the raw frame and
  the file are both in hand.

## Acceptance

- conflict_surfacing_recall (eval v2, family c) moves from 0.00 baseline to
  at least 0.95, with every other gating metric unchanged. That metric is
  the done-condition for this spec.
- No new path allows any record mutation without an approval event attached.
- The eval harness continues to pass on both runners at every commit.

## Output Contracts (slice 4, submit-side)

Submit-side work, built after the dashboard. Recorded here so the store and
the submitter are designed with it in view.

The user specifies target output fields in a per-target config. Each entry
carries:
- target field name, as the destination system expects it
- source canonical field it draws from
- required flag
- format

The submitter renders approved current records through the contract. Records
are not reshaped anywhere earlier in the graph: intake keeps its canonical
schema, and the contract is applied at the boundary where output is produced.

Rules:
- Missing required output fields BLOCK, with needs-follow-up. The batch does
  not go out partially rendered and the gap is named.
- Contracts are config, not code. Adding or changing a target must not
  require a code change or a redeploy.
- No value is ever invented for an unmapped field. Nothing is defaulted,
  inferred, or backfilled to satisfy a contract. An absent value stays absent
  and, if required, blocks.

Relationship to ADR-002 Decision 3: consumer contracts describe what a
downstream AGENT requires and drive per-batch coverage reporting. Output
contracts describe how a record is RENDERED for a target. They are adjacent
and may share config shape, but they are separate mechanisms and should not
be collapsed into one without a decision saying so.

### Slice 4 as built, 2026-08-02

DRY RUN, ENFORCED STRUCTURALLY. Preview over proposed values is allowed and
useful. It cannot reach the submit path by construction, not by a flag:
render_preview returns a DryRunRender and render_for_submit returns an
ApprovedRender, and submission_payload accepts only the latter. The mode is
the type, so there is nothing to set wrongly and no conversion between them.
A test attempts the submission and asserts it raises, including after
mutating the object's mode attribute, which changes nothing.

SUBMIT PATH TRACES EVERY ROW. Beyond the type guard, submission_payload
re-checks every rendered row against current_records and refuses any that
does not trace to an approved record. Two independent guards, because a
hand-assembled or stale ApprovedRender would otherwise satisfy the type check
alone. A contract with no sku_id field is refused outright, since its rows
could not be traced at all.

FIRST CUT. One real contract, config/output_contracts/demand_agent.yaml, a
consumer inside this multi-agent system. It requires sku_id and
monthly_outbound only, and optionally maps description, velocity_band,
handling_group, min_confidence, effective_at and effective_at_source.
Generic and synthetic throughout, with no client vocabulary.

THIS CONTRACT IS ALSO THE WORKING DRAFT OF AGENT TWO'S INPUT INTERFACE. What
the demand agent reads is defined here, in config, before that agent exists,
so it can be designed against the contract without touching intake internals.
That is ADR-002 Decision 3 made concrete: choosing the second agent becomes a
product decision rather than an architecture blocker.

velocity_band and handling_group are computed during classification, which
runs after the merge node writes observations, so the store does not carry
them yet. They stay in the contract as optional and currently unmapped, which
means the agent gets a stable column set now and real values once the
pipeline records post-classification fields. min_confidence is the WEAKEST
header-mapping confidence among the fields that built a record, so a record is
never presented as more trustworthy than its shakiest mapped field, and
effective_at_source lets the agent tell a stated data date from one inferred
off a file timestamp. One deliberately broken fixture,
config/output_contracts/fixtures/broken_missing_required.yaml, requires
unit_cost, which no adapter produces, so every record blocks. Fixtures live
in their own directory and target discovery does not scan it, so the broken
one can never be deployed by accident.

BEHAVIOUR CONFIRMED BY TEST. A required field with no value blocks the record
with review_status BLOCKED and reason needs-follow-up, and the blocked row's
cell stays empty rather than becoming a zero or a placeholder. An unmapped
optional field emits its column with an empty value. A format type outside
the settled scope is refused at load time with a message naming
contract_schema_version as the way to widen it.

Settled 2026-08-02:

- FORMAT SCOPE: numeric precision, date rendering, and unit label
  presentation. Nothing else. No string casing, no templating. A target that
  needs more gets a contract schema version bump, not a creeping feature.
- CONFIG LOCATION: config/output_contracts/<target>.yaml, YAML for human
  editability, pyyaml pinned. The config directory is tracked in git:
  contracts are part of the deployment's definition, not runtime state.
- NEEDS-FOLLOW-UP is not a new status. It is a reason attached to the
  existing BLOCKED vocabulary. The status enum stays small and the reasons
  carry the nuance.
- UNMAPPED OPTIONAL FIELD: emit the column, leave the value empty. Receiving
  systems expect stable column sets, so a missing column breaks their
  ingestion while a visibly blank cell is honest absence. Blank is not an
  invented value. Required and unmappable remains a block.

## Out of scope for this build

- Unit-ambiguity detection (eval v2 family b): separate future work, its own
  design pass. The store's honest-uncertainty shape (assumed vs declared)
  is designed to make it cheap later, but it is not built here.
- New adapters, consumer contract registration, Postgres record store.
  SQLite now; the store sits behind plain functions so the backend can
  change later without touching policy.
- Output contracts. Specified above, built as slice 4 on the submit side.
