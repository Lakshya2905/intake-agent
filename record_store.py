"""Record store: append-only observations plus a current-record view.

Slice 1 of docs/record_store_spec.md. Storage and read functions only; no
graph wiring, no merge node, no dashboard. Plain testable functions, so the
one rule the spec is built on is verifiable rather than asserted:

    NOTHING MUTATES A RECORD WITHOUT HUMAN APPROVAL.

Two tables, per the amendment recorded in the spec:
  observations        immutable facts. What a source file said, once.
  observation_events  append-only decisions about those facts.

An observation's current status is its latest event. Approve, reject and
supersede all APPEND an event; none of them touch the fact. UPDATE and DELETE
are blocked by triggers on both tables, so the guarantee holds against code
that has not been written yet.

Ordering follows the data date (effective_at), never ingest order or filename,
per spec section "Ordering and dates". A decision outranks the date: once an
observation is superseded it leaves the current-record view regardless of how
recent its data date is.
"""
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from schema import UNIT_SOURCES

ROOT = Path(__file__).parent
DEFAULT_STORE = ROOT / "data" / "records.db"


def default_store_path():
    """Where the record store lives. INTAKE_RECORD_STORE overrides, which is
    what lets the review app be exercised against a throwaway store instead of
    whatever happens to be in data/."""
    import os
    return Path(os.environ.get("INTAKE_RECORD_STORE", str(DEFAULT_STORE)))

STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_SUPERSEDED = "superseded"

DECLARED = "declared"
DECLARED_INFERRED = "declared_inferred_convention"
ASSUMED_MTIME = "assumed_mtime"
EFFECTIVE_AT_SOURCES = (DECLARED, DECLARED_INFERRED, ASSUMED_MTIME)

DMY = "dmy"   # day first, 03/04/2026 is 3 April
MDY = "mdy"   # month first, 03/04/2026 is 4 March

KIND_SOURCE = "source_derived"
KIND_HUMAN = "human_declared"
KINDS = (KIND_SOURCE, KIND_HUMAN)

# The measurements a tier judgement rests on. An approved change to any of
# these puts a human tier override back in front of a person.
BASIS_FIELDS = ("unit_weight_lb", "unit_length_in", "unit_width_in",
                "unit_height_in")
TIER_FIELD = "tier"

# Rejections and supersessions are overrides of what the data or the clock
# says, so the spec requires a reason code on both.
REASON_REQUIRED = (STATUS_REJECTED, STATUS_SUPERSEDED)

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS observations (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id              TEXT NOT NULL,
    field               TEXT NOT NULL,
    value               TEXT,
    value_num           REAL,
    source_file         TEXT NOT NULL,
    source_cell         TEXT,
    conversion_applied  TEXT,
    confidence          REAL,
    observed_at         TEXT NOT NULL,
    effective_at        TEXT NOT NULL,
    effective_at_source TEXT NOT NULL
        CHECK (effective_at_source IN
               ('declared','declared_inferred_convention','assumed_mtime')),
    batch_id            TEXT NOT NULL,
    -- Where the value came from. A reviewer asserting a tier is not the same
    -- kind of fact as a vendor file stating a weight, and the difference has
    -- to survive in the data rather than in a convention.
    kind                TEXT NOT NULL DEFAULT 'source_derived'
        CHECK (kind IN ('source_derived','human_declared')),
    -- For a human_declared value: the measurements it was decided against,
    -- as JSON. This is what makes the override falsifiable later.
    basis               TEXT,
    -- Who ASSERTED a human_declared value. Distinct from whoever later
    -- approved it: the same person does both in today's UI, but that is a
    -- property of the UI and must not be inferred from the data.
    declared_by         TEXT,
    -- Whether the source stated this value's unit or the canonical reading
    -- was assumed. NULL means not recorded: observations written before
    -- detection existed have unknown provenance, and backfilling them with a
    -- guess would invent the very thing this column exists to expose.
    unit_source         TEXT
        CHECK (unit_source IS NULL OR unit_source IN
               ('declared','assumed','inferred_source_convention',
                'inferred_internal','inferred_plausibility')),
    CHECK (kind <> 'human_declared'
           OR (declared_by IS NOT NULL AND length(trim(declared_by)) > 0))
);

-- One row per human act. A bulk approval of 800 fields writes 800 events and
-- exactly one act, so status stays per-observation while the audit trail
-- records a single decision covering its members.
CREATE TABLE IF NOT EXISTS approval_acts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL
        CHECK (kind IN ('approve','bulk_approve','reject','resolve_conflict')),
    reviewer     TEXT NOT NULL CHECK (length(trim(reviewer)) > 0),
    acted_at     TEXT NOT NULL,
    reason_code  TEXT,
    scope        TEXT,
    member_count INTEGER NOT NULL,
    batch_id     TEXT,
    tolerance_config_version INTEGER
);

CREATE TABLE IF NOT EXISTS observation_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id INTEGER NOT NULL REFERENCES observations(id),
    status         TEXT NOT NULL
        CHECK (status IN ('proposed','approved','rejected','superseded')),
    decided_by     TEXT,
    decided_at     TEXT NOT NULL,
    reason_code    TEXT,
    batch_id       TEXT,
    note           TEXT,
    act_id         INTEGER REFERENCES approval_acts(id),
    -- The tolerance config version that justified this decision, so a past
    -- bulk approval can be read back against the rule in force at the time.
    tolerance_config_version INTEGER,
    -- A named reviewer on every decision. Anonymous approval is structurally
    -- impossible, not merely discouraged.
    CHECK (status = 'proposed'
           OR (decided_by IS NOT NULL AND length(trim(decided_by)) > 0)),
    -- Rejections and supersessions carry a reason code, as training signal.
    CHECK (status NOT IN ('rejected','superseded')
           OR (reason_code IS NOT NULL AND length(trim(reason_code)) > 0))
);

CREATE INDEX IF NOT EXISTS idx_obs_sku_field ON observations(sku_id, field);
CREATE INDEX IF NOT EXISTS idx_events_obs
    ON observation_events(observation_id, id);

-- Append-only, enforced by the database rather than by convention.
CREATE TRIGGER IF NOT EXISTS observations_no_update
BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'observations is append-only'); END;

CREATE TRIGGER IF NOT EXISTS observations_no_delete
BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'observations is append-only'); END;

CREATE TRIGGER IF NOT EXISTS observation_events_no_update
BEFORE UPDATE ON observation_events
BEGIN SELECT RAISE(ABORT, 'observation_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS observation_events_no_delete
BEFORE DELETE ON observation_events
BEGIN SELECT RAISE(ABORT, 'observation_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS approval_acts_no_update
BEFORE UPDATE ON approval_acts
BEGIN SELECT RAISE(ABORT, 'approval_acts is append-only'); END;

CREATE TRIGGER IF NOT EXISTS approval_acts_no_delete
BEFORE DELETE ON approval_acts
BEGIN SELECT RAISE(ABORT, 'approval_acts is append-only'); END;

"""

# Views are created after any column migration, since they select columns that
# an older store may not have had yet. They are derived, so they are dropped
# and rebuilt rather than left stale.
VIEWS = """
DROP VIEW IF EXISTS current_records;
DROP VIEW IF EXISTS observation_status;

-- An observation joined to its latest event: its current status.
CREATE VIEW observation_status AS
SELECT o.*,
       e.id AS event_id, e.status, e.decided_by, e.decided_at,
       e.reason_code, e.note, e.act_id, e.tolerance_config_version,
       o.kind AS observation_kind
FROM observations o
JOIN observation_events e
  ON e.id = (SELECT id FROM observation_events
              WHERE observation_id = o.id ORDER BY id DESC LIMIT 1);

-- Current record: the latest APPROVED observation per SKU-field, ranked by
-- data date. Superseded and rejected observations are not candidates, which
-- is how a human decision outranks a more recent effective_at.
CREATE VIEW current_records AS
SELECT * FROM (
    SELECT s.*, ROW_NUMBER() OVER (
        PARTITION BY s.sku_id, s.field
        ORDER BY s.effective_at DESC, s.observed_at DESC, s.id DESC) AS rn
    FROM observation_status s
    WHERE s.status = 'approved')
WHERE rn = 1;
"""


# ---------------- effective_at resolution ----------------

# Formats with no day/month ambiguity in them.
_DATE_FORMATS = ("%Y/%m/%d", "%Y%m%d", "%d %b %Y", "%b %d %Y",
                 "%d %B %Y", "%B %d %Y", "%d-%b-%Y", "%d-%B-%Y")
# All-numeric d/m/y or m/d/y, where order cannot be read off the value alone.
_AMBIGUOUS_FORM = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})$")
_NULLISH = {"", "nan", "nat", "none", "null", "n/a"}


def _as_utc(dt):
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _full_year(y):
    y = int(y)
    if y >= 100:
        return y
    return 2000 + y if y <= 68 else 1900 + y  # POSIX %y convention


def date_evidence(raw):
    """Which convention a single value PROVES, or None if it proves nothing.

    13/04/2026 can only be day-first, because there is no month 13. A value
    where both leading parts are 12 or under proves nothing on its own.
    """
    if raw is None:
        return None
    m = _AMBIGUOUS_FORM.match(str(raw).strip())
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    if a > 12 and b <= 12:
        return DMY
    if b > 12 and a <= 12:
        return MDY
    return None


def infer_date_convention(values):
    """Infer one file's date convention from its own unambiguous rows.

    Return (convention, reason). reason is decisive, conflicting or
    no_evidence. Conflicting evidence yields no convention: a file containing
    both 13/04 and 04/13 is not a file whose convention we know.
    """
    seen = {e for e in (date_evidence(v) for v in values) if e is not None}
    if len(seen) == 1:
        return seen.pop(), "decisive"
    if len(seen) > 1:
        return None, "conflicting"
    return None, "no_evidence"


def _from_ambiguous_form(s, convention):
    """Return (datetime, provenance) for an all-numeric date, or (None, None)."""
    m = _AMBIGUOUS_FORM.match(s)
    if not m:
        return None, None
    a, b = int(m.group(1)), int(m.group(2))
    year = _full_year(m.group(3))
    proven = date_evidence(s)
    if proven is not None:
        order, provenance = proven, DECLARED
    elif convention in (DMY, MDY):
        order, provenance = convention, DECLARED_INFERRED
    else:
        return None, None  # ambiguous and no evidence in the file: abstain
    day, month = (a, b) if order == DMY else (b, a)
    try:
        return datetime(year, month, day, tzinfo=timezone.utc), provenance
    except ValueError:
        return None, None


def resolve_declared(raw, convention=None):
    """Parse a declared 'as of' value.

    Return (aware UTC datetime, provenance) or (None, None). Provenance is
    DECLARED when the value reads unambiguously on its own, and
    DECLARED_INFERRED when an ambiguous value was resolved using a convention
    inferred from other rows of the same file.
    """
    if raw is None:
        return None, None
    if isinstance(raw, datetime):
        return _as_utc(raw), DECLARED
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=timezone.utc), DECLARED

    s = str(raw).strip()
    if s.lower() in _NULLISH:
        return None, None

    dt, provenance = _from_ambiguous_form(s, convention)
    if dt is not None:
        return dt, provenance
    if _AMBIGUOUS_FORM.match(s):
        return None, None  # ambiguous form that stayed unresolved

    try:
        return _as_utc(datetime.fromisoformat(s)), DECLARED
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return _as_utc(datetime.strptime(s, fmt)), DECLARED
        except ValueError:
            continue
    return None, None


def resolve_effective_at(declared_raw, source_path, convention=None):
    """Return (iso_utc, effective_at_source).

    A declared 'as of' value wins, either read directly or resolved through
    the file's inferred convention. Otherwise the file's modified time stands
    in, recorded as assumed rather than declared so the weaker provenance
    claim stays visible downstream instead of being invented.
    """
    declared, provenance = resolve_declared(declared_raw, convention)
    if declared is not None:
        return declared.isoformat(), provenance
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(
            f"no usable declared date and {path} is missing, so effective_at "
            "cannot be established")
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return mtime.isoformat(), ASSUMED_MTIME


# ---------------- store ----------------

def _now():
    return datetime.now(timezone.utc).isoformat()


def _to_num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _migrate(conn):
    """Add columns introduced after a store was first created. ADD COLUMN is
    DDL, not an UPDATE, so the append-only triggers are untouched and no row
    is rewritten."""
    existing = {r["name"] for r in
                conn.execute("PRAGMA table_info(observation_events)")}
    for name, decl in (("act_id", "INTEGER"),
                       ("tolerance_config_version", "INTEGER")):
        if name not in existing:
            conn.execute(
                f"ALTER TABLE observation_events ADD COLUMN {name} {decl}")
    # NOT NULL with a default backfills existing rows in place. The CHECK on
    # kind only exists on stores created fresh, since SQLite cannot add one
    # to an existing table; the function layer enforces it either way.
    obs_cols = {r["name"] for r in conn.execute("PRAGMA table_info(observations)")}
    if "kind" not in obs_cols:
        conn.execute("ALTER TABLE observations ADD COLUMN kind TEXT NOT NULL "
                     "DEFAULT 'source_derived'")
    if "basis" not in obs_cols:
        conn.execute("ALTER TABLE observations ADD COLUMN basis TEXT")
    if "declared_by" not in obs_cols:
        conn.execute("ALTER TABLE observations ADD COLUMN declared_by TEXT")
    if "unit_source" not in obs_cols:
        # Nullable on purpose: rows written before detection existed have
        # unknown unit provenance, not assumed provenance.
        conn.execute("ALTER TABLE observations ADD COLUMN unit_source TEXT")


def init_schema(conn):
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.executescript(VIEWS)
    conn.commit()
    return conn


def open_store(path=None):
    """Open (creating if needed) the record store. Pass ':memory:' for tests."""
    if path is None:
        path = default_store_path()
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return init_schema(conn)


def record_observation(conn, sku_id, field, value, source_file, batch_id,
                       effective_at, effective_at_source,
                       source_cell=None, conversion_applied=None,
                       confidence=None, observed_at=None,
                       kind=KIND_SOURCE, basis=None, declared_by=None,
                       unit_source=None):
    """Append one observed fact and its automatic 'proposed' event.

    effective_at and effective_at_source come from resolve_effective_at; they
    are passed in rather than derived here so date policy stays a pure
    function with its own tests.
    """
    if effective_at_source not in EFFECTIVE_AT_SOURCES:
        raise ValueError(f"unknown effective_at_source: {effective_at_source!r}")
    if kind not in KINDS:
        raise ValueError(f"unknown observation kind: {kind!r}")
    if unit_source is not None and unit_source not in UNIT_SOURCES:
        raise ValueError(f"unknown unit_source: {unit_source!r}")
    if kind == KIND_HUMAN and basis is None:
        raise ValueError(
            "a human_declared observation must carry the basis it was decided "
            "against, or it cannot be invalidated when that basis changes")
    if kind == KIND_HUMAN and not (declared_by or "").strip():
        raise ValueError(
            "a human_declared observation must name who asserted it; the "
            "approver is a different fact and must not stand in for the author")
    with conn:
        cur = conn.execute(
            """INSERT INTO observations
               (sku_id, field, value, value_num, source_file, source_cell,
                conversion_applied, confidence, observed_at, effective_at,
                effective_at_source, batch_id, kind, basis, declared_by,
                unit_source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sku_id, field, None if value is None else str(value),
             _to_num(value), source_file, source_cell, conversion_applied,
             confidence, observed_at or _now(), effective_at,
             effective_at_source, batch_id, kind,
             None if basis is None else json.dumps(basis, sort_keys=True),
             declared_by, unit_source))
        obs_id = cur.lastrowid
        conn.execute(
            """INSERT INTO observation_events
               (observation_id, status, decided_by, decided_at, batch_id)
               VALUES (?,?,?,?,?)""",
            (obs_id, STATUS_PROPOSED, None, _now(), batch_id))
    return obs_id


def _append_event(conn, observation_id, status, decided_by,
                  reason_code=None, batch_id=None, note=None, act_id=None,
                  tolerance_config_version=None):
    """The only way any status changes. Appends; never updates."""
    if status in REASON_REQUIRED and not (reason_code or "").strip():
        raise ValueError(f"{status} requires a reason code")
    if status != STATUS_PROPOSED and not (decided_by or "").strip():
        raise ValueError(f"{status} requires a named reviewer")
    with conn:
        cur = conn.execute(
            """INSERT INTO observation_events
               (observation_id, status, decided_by, decided_at, reason_code,
                batch_id, note, act_id, tolerance_config_version)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (observation_id, status, decided_by, _now(), reason_code,
             batch_id, note, act_id, tolerance_config_version))
    return cur.lastrowid


def approve(conn, observation_id, reviewer, reason_code=None,
            batch_id=None, note=None):
    return _append_event(conn, observation_id, STATUS_APPROVED, reviewer,
                         reason_code, batch_id, note)


def reject(conn, observation_id, reviewer, reason_code,
           batch_id=None, note=None):
    return _append_event(conn, observation_id, STATUS_REJECTED, reviewer,
                         reason_code, batch_id, note)


def supersede(conn, observation_id, reviewer, reason_code,
              batch_id=None, note=None):
    """Retire an approved observation. This is a decision, so it removes the
    observation from the current-record view no matter how recent its data
    date is."""
    return _append_event(conn, observation_id, STATUS_SUPERSEDED, reviewer,
                         reason_code, batch_id, note)


# ---------------- acts: one human decision, many members ----------------

# Machine-generated consequences of a human approval, not decisions of their own.
REASON_SUPERSEDED_BY_APPROVAL = "superseded_by_approval"
REASON_BASIS_CHANGED = "basis_changed"


def live_tier_override(conn, sku_id):
    """The approved human tier override for a SKU, or None.

    Only an approved one counts. Invalidation demotes a stale override back to
    proposed, so 'live' needs no extra freshness check here.
    """
    row = conn.execute(
        """SELECT * FROM observation_status
            WHERE sku_id = ? AND field = ? AND kind = ? AND status = ?
         ORDER BY id DESC LIMIT 1""",
        (sku_id, TIER_FIELD, KIND_HUMAN, STATUS_APPROVED)).fetchone()
    return dict(row) if row else None


def _invalidate_dependent_overrides(conn, sku_id, field, new_value, reviewer,
                                    act_id=None, batch_id=None):
    """An approved change to a basis field puts dependent tier overrides back
    in the queue. A human judgement never silently outlives its evidence.

    The basis snapshot decides: if the approved value matches what the
    override was decided against, nothing changed and the override stands. No
    snapshot means the claim cannot be checked, so it is flagged.
    """
    if field not in BASIS_FIELDS:
        return []
    override = live_tier_override(conn, sku_id)
    if override is None:
        return []

    basis = None
    if override.get("basis"):
        try:
            basis = json.loads(override["basis"])
        except (TypeError, ValueError):
            basis = None
    if basis is not None and field in basis:
        try:
            if float(basis[field]) == float(new_value):
                return []  # the evidence it was decided against is unchanged
        except (TypeError, ValueError):
            pass

    # Re-proposing, not rejecting: the reviewer decides again, we do not
    # decide for them by throwing their judgement away.
    _append_event(conn, override["id"], STATUS_PROPOSED, reviewer,
                  REASON_BASIS_CHANGED, batch_id,
                  f"basis field {field} approved as {new_value}; "
                  f"override decided against {basis.get(field) if basis else 'unknown basis'}",
                  act_id)
    return [override["id"]]


def record_act(conn, kind, reviewer, member_count, reason_code=None,
               scope=None, batch_id=None, tolerance_config_version=None):
    """Log one human act. A bulk approval of 800 fields is one act."""
    if not (reviewer or "").strip():
        raise ValueError("an act requires a named reviewer")
    with conn:
        cur = conn.execute(
            """INSERT INTO approval_acts
               (kind, reviewer, acted_at, reason_code, scope, member_count,
                batch_id, tolerance_config_version)
               VALUES (?,?,?,?,?,?,?,?)""",
            (kind, reviewer, _now(), reason_code, scope, member_count,
             batch_id, tolerance_config_version))
    return cur.lastrowid


def _prior_current_id(conn, sku_id, field, exclude_id):
    row = conn.execute(
        "SELECT id FROM current_records WHERE sku_id = ? AND field = ?",
        (sku_id, field)).fetchone()
    if row is None or row["id"] == exclude_id:
        return None
    return row["id"]


def approve_change(conn, observation_id, reviewer, reason_code=None,
                   act_id=None, batch_id=None, tolerance_config_version=None,
                   supersede_prior=True):
    """Approve one proposed observation.

    The value it replaces is superseded under the same act and reviewer, so
    the event log answers why a value stopped being current without anyone
    having to re-derive it from dates.
    """
    target = conn.execute(
        "SELECT sku_id, field, value FROM observations WHERE id = ?",
        (observation_id,)).fetchone()
    if target is None:
        raise ValueError(f"no observation {observation_id}")
    prior = _prior_current_id(conn, target["sku_id"], target["field"],
                              observation_id) if supersede_prior else None
    _append_event(conn, observation_id, STATUS_APPROVED, reviewer, reason_code,
                  batch_id, None, act_id, tolerance_config_version)
    if prior is not None:
        _append_event(conn, prior, STATUS_SUPERSEDED, reviewer,
                      REASON_SUPERSEDED_BY_APPROVAL, batch_id,
                      f"superseded by observation {observation_id}", act_id,
                      tolerance_config_version)
    _invalidate_dependent_overrides(conn, target["sku_id"], target["field"],
                                    target["value"], reviewer, act_id, batch_id)
    return act_id


def bulk_approve(conn, observation_ids, reviewer, reason_code=None, scope=None,
                 batch_id=None, tolerance_config_version=None):
    """Approve a group of within-tolerance changes as ONE act.

    Reason code is optional here and only here: approving a change that sits
    inside the configured tolerance is not an override. The tolerance config
    version is recorded on the act and on every event it covers.
    """
    ids = list(observation_ids)
    act_id = record_act(conn, "bulk_approve", reviewer, len(ids), reason_code,
                        scope, batch_id, tolerance_config_version)
    for oid in ids:
        approve_change(conn, oid, reviewer, reason_code, act_id, batch_id,
                       tolerance_config_version)
    return act_id


def resolve_conflict(conn, chosen_id, rejected_ids, reviewer, reason_code,
                     batch_id=None):
    """Settle a conflict by choosing. The values not chosen are rejected with
    the same reason under the same act; nothing is silently dropped."""
    if not (reason_code or "").strip():
        raise ValueError("resolving a conflict requires a reason code")
    rejected = list(rejected_ids)
    act_id = record_act(conn, "resolve_conflict", reviewer,
                        1 + len(rejected), reason_code,
                        f"conflict resolved in favour of {chosen_id}", batch_id)
    approve_change(conn, chosen_id, reviewer, reason_code, act_id, batch_id)
    for oid in rejected:
        _append_event(conn, oid, STATUS_REJECTED, reviewer, reason_code,
                      batch_id, f"not chosen; {chosen_id} approved", act_id)
    return act_id


def act_log(conn, act_id=None):
    """Acts newest first, with the number of events each one actually wrote."""
    sql = """SELECT a.*, (SELECT COUNT(*) FROM observation_events e
                           WHERE e.act_id = a.id) AS events_written
               FROM approval_acts a"""
    params = ()
    if act_id is not None:
        sql += " WHERE a.id = ?"
        params = (act_id,)
    return conn.execute(sql + " ORDER BY a.id DESC", params).fetchall()


# ---------------- derived training signal ----------------

def override_log_rows(conn):
    """Derive the training-signal log from the store.

    The store is the single write path; this is an export, not a second
    ledger. Every decision carrying a reason code appears, which is every
    rejection, every supersession and every conflict resolution.
    """
    sql = """
        SELECT e.id AS event_id, e.decided_at AS at, e.status, e.decided_by,
               e.reason_code, e.note, e.act_id, e.tolerance_config_version,
               a.kind AS act_kind, a.member_count,
               o.sku_id, o.field, o.value, o.source_file,
               o.effective_at, o.effective_at_source
          FROM observation_events e
          JOIN observations o ON o.id = e.observation_id
     LEFT JOIN approval_acts a ON a.id = e.act_id
         WHERE e.reason_code IS NOT NULL
      ORDER BY e.id DESC
    """
    return [dict(r) for r in conn.execute(sql)]


def export_override_log(conn, path):
    """Write the derived log as JSONL. Regenerated wholesale each time,
    because it is a projection of the store rather than an append target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = override_log_rows(conn)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return len(rows)


def freeze_legacy_override_log(path):
    """Retire the hand-appended log to a historical name, once.

    The old file was written directly by the review UI before the store
    existed. It is kept, never merged: rewriting history to look like it came
    from the store would be a fiction.
    """
    path = Path(path)
    if not path.exists():
        return None
    historical = path.with_name("override_log.historical.jsonl")
    if historical.exists():
        return historical
    path.rename(historical)
    return historical


def status_of(conn, observation_id):
    row = conn.execute(
        "SELECT status FROM observation_status WHERE id = ?",
        (observation_id,)).fetchone()
    return row["status"] if row else None


def current_records(conn, sku_id=None, field=None):
    sql = "SELECT * FROM current_records"
    where, params = [], []
    if sku_id is not None:
        where.append("sku_id = ?")
        params.append(sku_id)
    if field is not None:
        where.append("field = ?")
        params.append(field)
    if where:
        sql += " WHERE " + " AND ".join(where)
    return conn.execute(sql + " ORDER BY sku_id, field", params).fetchall()


def current_value(conn, sku_id, field):
    rows = current_records(conn, sku_id, field)
    return rows[0]["value"] if rows else None


def field_history(conn, sku_id, field):
    """Every observation for one SKU-field with its current status, newest
    data date first. Superseded values stay visible forever."""
    return conn.execute(
        """SELECT * FROM observation_status
           WHERE sku_id = ? AND field = ?
           ORDER BY effective_at DESC, observed_at DESC, id DESC""",
        (sku_id, field)).fetchall()


# ---------------- batch ingest and conflict detection ----------------

# Header variants for a declared "as of" date. Kept here rather than in
# schema.py because it drives provenance, not canonical field mapping.
AS_OF_SYNONYMS = ("as of", "as of date", "as_of", "as_of_date", "data date",
                  "data_date", "effective date", "effective_at", "valid from",
                  "snapshot date", "extract date", "report date")

# Fields worth keeping observations for. Provenance rides on the value, so
# this is every canonical field the extractor can produce.
OBSERVED_FIELDS = ("unit_weight_lb", "unit_length_in", "unit_width_in",
                   "unit_height_in", "units_per_case", "case_weight_lb",
                   "cases_per_pallet", "monthly_outbound", "storage_sqft",
                   "temp_requirement", "hazmat_flag", "description")


def find_as_of_column(columns):
    """The declared data-date column, or None. Exact-ish match only: guessing
    which column is a date is how you end up dating records by a ship date."""
    for col in columns:
        norm = re.sub(r"[^a-z0-9 ]", " ", str(col).lower()).strip()
        norm = re.sub(r"\s+", " ", norm)
        if norm in AS_OF_SYNONYMS:
            return col
    return None


def file_effective_at(df, source_path):
    """Resolve one file's effective_at once, using its own rows as evidence.

    Returns (iso_utc, effective_at_source). The convention is inferred across
    the whole column, so an ambiguous row is read the way its unambiguous
    neighbours are.
    """
    col = find_as_of_column(df.columns) if df is not None else None
    if col is None:
        return resolve_effective_at(None, source_path)
    values = [v for v in df[col].tolist()]
    convention, _reason = infer_date_convention(values)
    first = next((v for v in values if str(v).strip().lower() not in _NULLISH),
                 None)
    return resolve_effective_at(first, source_path, convention=convention)


def record_batch(conn, records, batch_id, effective_at_by_file,
                 provenance_by_file=None):
    """Write one observation per (record, field) present, plus its automatic
    proposed event. Bulk path: one transaction for the whole batch.

    records: canonical dicts carrying sku_id, source_file and source_row.
    effective_at_by_file: {source_file: (iso, effective_at_source)}
    provenance_by_file: {source_file: mapping_report}, supplying the source
        column, the unit conversion applied and the header-match confidence,
        so an observation can name the cell it came from.
    """
    now = _now()
    provenance_by_file = provenance_by_file or {}
    rows = []
    for rec in records:
        sku = rec.get("sku_id")
        if sku is None or str(sku).strip() == "":
            continue  # no identity, nothing to attach an observation to
        source_file = rec.get("source_file")
        eff, eff_src = effective_at_by_file.get(
            source_file, (now, ASSUMED_MTIME))
        report = provenance_by_file.get(source_file) or {}
        columns = report.get("field_columns") or {}
        conversions = report.get("unit_conversions") or {}
        confidences = report.get("field_confidence") or {}
        unit_sources = report.get("field_unit_source") or {}
        source_row = rec.get("source_row")
        for field in OBSERVED_FIELDS:
            if field not in rec:
                continue
            value = rec[field]
            if value is None or (isinstance(value, float) and value != value):
                continue  # absent stays absent; never invent a value
            column = columns.get(field)
            cell = (f"{column}#row{int(source_row)}"
                    if column and source_row else None)
            rows.append((str(sku), field, str(value), _to_num(value),
                         source_file, cell, conversions.get(field),
                         confidences.get(field), now, eff, eff_src,
                         batch_id, unit_sources.get(field)))
    if not rows:
        return 0
    with conn:
        conn.executemany(
            """INSERT INTO observations
               (sku_id, field, value, value_num, source_file, source_cell,
                conversion_applied, confidence, observed_at, effective_at,
                effective_at_source, batch_id, unit_source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        # every new observation gets its proposed event, in one statement
        conn.execute(
            """INSERT INTO observation_events
                   (observation_id, status, decided_by, decided_at, batch_id)
               SELECT o.id, ?, NULL, ?, o.batch_id
                 FROM observations o
                WHERE o.batch_id = ?
                  AND NOT EXISTS (SELECT 1 FROM observation_events e
                                   WHERE e.observation_id = o.id)""",
            (STATUS_PROPOSED, now, batch_id))
    return len(rows)


def detect_conflicts(conn, batch_id):
    """SKU-fields observed with more than one distinct value in this batch.

    Returns {(sku_id, field): [values]}. Scoped to the batch: a value that
    disagrees with a previously APPROVED record is a proposed change, which is
    a different card and a later slice.
    """
    sql = """
        SELECT sku_id, field, GROUP_CONCAT(DISTINCT value) AS vals
          FROM observations
         WHERE batch_id = ? AND value IS NOT NULL
      GROUP BY sku_id, field
        HAVING COUNT(DISTINCT value) > 1
    """
    out = {}
    for row in conn.execute(sql, (batch_id,)):
        out[(row["sku_id"], row["field"])] = sorted(row["vals"].split(","))
    return out


def annotate_conflicts(df, conflicts):
    """Append conflict:<field> to validation_flags for conflicted SKUs.

    Flags, never fixes: both disagreeing values stay in the staged output and
    neither is chosen. Every row of a conflicted SKU is marked, so a reviewer
    landing on either one is told the other exists.
    """
    if df.empty or not conflicts:
        return df
    by_sku = {}
    for (sku, field) in conflicts:
        by_sku.setdefault(str(sku), []).append(field)
    df = df.copy()
    if "validation_flags" not in df.columns:
        df["validation_flags"] = ""

    def mark(row):
        existing = row.get("validation_flags") or ""
        fields = by_sku.get(str(row.get("sku_id")))
        if not fields:
            return existing
        added = ";".join(f"conflict:{f}" for f in sorted(fields))
        return f"{existing};{added}" if existing else added

    df["validation_flags"] = df.apply(mark, axis=1)
    return df


def event_log(conn, observation_id):
    """The full append-only decision trail for one observation, oldest first."""
    return conn.execute(
        "SELECT * FROM observation_events WHERE observation_id = ? ORDER BY id",
        (observation_id,)).fetchall()
