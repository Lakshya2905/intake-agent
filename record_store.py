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
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
DEFAULT_STORE = ROOT / "data" / "records.db"

STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_SUPERSEDED = "superseded"

DECLARED = "declared"
ASSUMED_MTIME = "assumed_mtime"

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
        CHECK (effective_at_source IN ('declared','assumed_mtime')),
    batch_id            TEXT NOT NULL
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

-- An observation joined to its latest event: its current status.
CREATE VIEW IF NOT EXISTS observation_status AS
SELECT o.*,
       e.id AS event_id, e.status, e.decided_by, e.decided_at,
       e.reason_code, e.note
FROM observations o
JOIN observation_events e
  ON e.id = (SELECT id FROM observation_events
              WHERE observation_id = o.id ORDER BY id DESC LIMIT 1);

-- Current record: the latest APPROVED observation per SKU-field, ranked by
-- data date. Superseded and rejected observations are not candidates, which
-- is how a human decision outranks a more recent effective_at.
CREATE VIEW IF NOT EXISTS current_records AS
SELECT * FROM (
    SELECT s.*, ROW_NUMBER() OVER (
        PARTITION BY s.sku_id, s.field
        ORDER BY s.effective_at DESC, s.observed_at DESC, s.id DESC) AS rn
    FROM observation_status s
    WHERE s.status = 'approved')
WHERE rn = 1;
"""


# ---------------- effective_at resolution ----------------

# Unambiguous formats only. Anything where day and month cannot be told apart
# is treated as unparseable on purpose: CLAUDE.md says abstention beats a
# defended guess, and silently reading 03/04 as March 4 is a defended guess.
_DATE_FORMATS = ("%Y/%m/%d", "%Y%m%d", "%d %b %Y", "%b %d %Y",
                 "%d %B %Y", "%B %d %Y", "%d-%b-%Y", "%d-%B-%Y")
_AMBIGUOUS = re.compile(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}")
_NULLISH = {"", "nan", "nat", "none", "null", "n/a"}


def _as_utc(dt):
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def parse_declared_date(raw):
    """Parse a declared 'as of' value. Return an aware UTC datetime, or None
    when absent, empty, or ambiguous. None means fall back to file mtime."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return _as_utc(raw)
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=timezone.utc)

    s = str(raw).strip()
    if s.lower() in _NULLISH:
        return None
    if _AMBIGUOUS.fullmatch(s):
        return None  # day/month order unknowable; abstain
    try:
        return _as_utc(datetime.fromisoformat(s))
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return _as_utc(datetime.strptime(s, fmt))
        except ValueError:
            continue
    return None


def resolve_effective_at(declared_raw, source_path):
    """Return (iso_utc, effective_at_source).

    A declared 'as of' value in the file wins. Otherwise the file's modified
    time stands in, recorded as assumed rather than declared so the weaker
    provenance claim is visible downstream instead of being invented.
    """
    declared = parse_declared_date(declared_raw)
    if declared is not None:
        return declared.isoformat(), DECLARED
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(
            f"no declared date and {path} is missing, so effective_at cannot "
            "be established")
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


def init_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def open_store(path=DEFAULT_STORE):
    """Open (creating if needed) the record store. Pass ':memory:' for tests."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return init_schema(conn)


def record_observation(conn, sku_id, field, value, source_file, batch_id,
                       effective_at, effective_at_source,
                       source_cell=None, conversion_applied=None,
                       confidence=None, observed_at=None):
    """Append one observed fact and its automatic 'proposed' event.

    effective_at and effective_at_source come from resolve_effective_at; they
    are passed in rather than derived here so date policy stays a pure
    function with its own tests.
    """
    if effective_at_source not in (DECLARED, ASSUMED_MTIME):
        raise ValueError(f"unknown effective_at_source: {effective_at_source!r}")
    with conn:
        cur = conn.execute(
            """INSERT INTO observations
               (sku_id, field, value, value_num, source_file, source_cell,
                conversion_applied, confidence, observed_at, effective_at,
                effective_at_source, batch_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sku_id, field, None if value is None else str(value),
             _to_num(value), source_file, source_cell, conversion_applied,
             confidence, observed_at or _now(), effective_at,
             effective_at_source, batch_id))
        obs_id = cur.lastrowid
        conn.execute(
            """INSERT INTO observation_events
               (observation_id, status, decided_by, decided_at, batch_id)
               VALUES (?,?,?,?,?)""",
            (obs_id, STATUS_PROPOSED, None, _now(), batch_id))
    return obs_id


def _append_event(conn, observation_id, status, decided_by,
                  reason_code=None, batch_id=None, note=None):
    """The only way any status changes. Appends; never updates."""
    if status in REASON_REQUIRED and not (reason_code or "").strip():
        raise ValueError(f"{status} requires a reason code")
    if status != STATUS_PROPOSED and not (decided_by or "").strip():
        raise ValueError(f"{status} requires a named reviewer")
    with conn:
        cur = conn.execute(
            """INSERT INTO observation_events
               (observation_id, status, decided_by, decided_at, reason_code,
                batch_id, note)
               VALUES (?,?,?,?,?,?,?)""",
            (observation_id, status, decided_by, _now(), reason_code,
             batch_id, note))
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


def event_log(conn, observation_id):
    """The full append-only decision trail for one observation, oldest first."""
    return conn.execute(
        "SELECT * FROM observation_events WHERE observation_id = ? ORDER BY id",
        (observation_id,)).fetchall()
