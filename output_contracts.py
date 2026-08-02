"""Output contracts: rendering approved records for a target system.

Slice 4 of docs/record_store_spec.md. Plain testable functions; the submit
node calls them, it does not reimplement them.

Two render modes, and they are DIFFERENT TYPES rather than a boolean, so a
dry run cannot reach the submit path by construction:

    render_preview()     -> DryRunRender     proposed values allowed
    render_for_submit()  -> ApprovedRender   approved current records only

submission_payload() accepts an ApprovedRender and nothing else. A DryRunRender
handed to it raises. There is no flag to flip and no code path that converts
one into the other; producing an ApprovedRender means going through the
approval check, which re-verifies every row against current_records.

Rules, from the spec:
- format covers numeric precision, date rendering and unit label presentation
  only. A unit label is a label; it never converts.
- a missing REQUIRED field blocks the record with needs-follow-up
- an unmapped OPTIONAL field emits the column with an empty value, because
  receiving systems expect stable column sets and a blank cell is honest
  absence
- no value is ever invented for an unmapped field
"""
from datetime import datetime
from pathlib import Path

import yaml

import record_store as rs

ROOT = Path(__file__).parent
CONTRACT_DIR = ROOT / "config" / "output_contracts"
FIXTURE_DIR = CONTRACT_DIR / "fixtures"

BLOCKED = "BLOCKED"
NEEDS_FOLLOW_UP = "needs-follow-up"   # a reason on BLOCKED, not a new status
EMPTY = ""

SUPPORTED_FORMATS = ("string", "number", "date")


# ---------------- contracts ----------------

def load_contract(name_or_path):
    """Load one contract by target name or explicit path."""
    path = Path(name_or_path)
    if not path.exists():
        path = CONTRACT_DIR / f"{name_or_path}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"no output contract at {path}")
    contract = yaml.safe_load(path.read_text())
    for field in contract.get("fields", []):
        kind = (field.get("format") or {}).get("type", "string")
        if kind not in SUPPORTED_FORMATS:
            raise ValueError(
                f"{contract.get('target')}.{field.get('target_field')}: format "
                f"type {kind!r} is outside the settled scope "
                f"{SUPPORTED_FORMATS}. Widening it is a contract_schema_version "
                f"bump, not a format option.")
    return contract


def list_targets():
    """Deployable targets. fixtures/ is deliberately not scanned."""
    if not CONTRACT_DIR.exists():
        return []
    return sorted(p.stem for p in CONTRACT_DIR.glob("*.yaml"))


# ---------------- formatting ----------------

def render_value(value, spec):
    """Render one value per its format spec. Returns EMPTY for absent input:
    absence is never filled in with a default."""
    if value is None or str(value).strip() == "":
        return EMPTY
    spec = spec or {}
    kind = spec.get("type", "string")

    if kind == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            return str(value)
        precision = int(spec.get("precision", 2))
        text = f"{number:.{precision}f}"
        label = spec.get("unit_label")
        return f"{text} {label}" if label else text

    if kind == "date":
        pattern = spec.get("pattern", "%Y-%m-%d")
        try:
            return datetime.fromisoformat(str(value)).strftime(pattern)
        except ValueError:
            return str(value)

    return str(value)


# ---------------- source of values ----------------

def approved_records(conn, sku_id=None):
    """Per-SKU field maps built ONLY from approved current records."""
    return _pivot(rs.current_records(conn, sku_id=sku_id))


def proposed_records(conn, sku_id=None):
    """Per-SKU field maps including values nobody has approved. Dry run only."""
    sql = """SELECT * FROM observation_status
              WHERE status IN ('proposed','approved')"""
    params = []
    if sku_id:
        sql += " AND sku_id = ?"
        params.append(sku_id)
    sql += " ORDER BY effective_at, observed_at, id"
    return _pivot(conn.execute(sql, params).fetchall())


def _pivot(rows):
    """Fold per-field rows into one map per SKU, carrying uncertainty with it.

    Two derived fields travel alongside the values, because ADR-002 Decision 3
    says a consumer receives the uncertainty along with the value:

    min_confidence  the WEAKEST header-mapping confidence among the fields
                    that built this record. A record is never presented as
                    more trustworthy than its shakiest mapped field.
    effective_at    the newest data date among contributing fields, with
                    effective_at_source recording how that date was arrived at.
    """
    out = {}
    for row in rows:
        sku = out.setdefault(row["sku_id"], {"sku_id": row["sku_id"]})
        sku[row["field"]] = row["value"]

        current = sku.get("effective_at")
        if current is None or row["effective_at"] > current:
            sku["effective_at"] = row["effective_at"]
            sku["effective_at_source"] = row["effective_at_source"]

        confidence = row["confidence"] if "confidence" in row.keys() else None
        if confidence is not None:
            worst = sku.get("min_confidence")
            sku["min_confidence"] = (confidence if worst is None
                                     else min(worst, confidence))
    return out


# ---------------- render results ----------------

class RenderResult:
    """Base. Never instantiated directly by callers, and deliberately not
    convertible: the mode is the type."""

    mode = "undefined"

    def __init__(self, target, contract_schema_version, rows, blocked):
        self.target = target
        self.contract_schema_version = contract_schema_version
        self.rows = rows
        self.blocked = blocked

    def __len__(self):
        return len(self.rows)

    def summary(self):
        return {"target": self.target, "mode": self.mode,
                "contract_schema_version": self.contract_schema_version,
                "rendered": len(self.rows), "blocked": len(self.blocked)}


class DryRunRender(RenderResult):
    """A preview over unapproved values. Cannot be submitted."""
    mode = "DRY RUN"


class ApprovedRender(RenderResult):
    """Rendered from approved current records only. The only submittable kind."""
    mode = "APPROVED"


def _render(contract, records, result_class):
    rows, blocked = [], []
    fields = contract.get("fields", [])
    for sku_id in sorted(records):
        values = records[sku_id]
        row, missing = {}, []
        for field in fields:
            target_field = field["target_field"]
            raw = values.get(field.get("source_field"))
            rendered = render_value(raw, field.get("format"))
            if field.get("required") and rendered == EMPTY:
                missing.append(target_field)
            # the column is emitted either way: stable column sets matter to
            # the receiving system, and blank is honest absence
            row[target_field] = rendered
        if missing:
            blocked.append({"sku_id": sku_id, "review_status": BLOCKED,
                            "reason": NEEDS_FOLLOW_UP,
                            "missing_required": missing, "row": row})
        else:
            rows.append(row)
    return result_class(contract.get("target"),
                        contract.get("contract_schema_version"), rows, blocked)


def render_preview(conn, contract, sku_id=None):
    """Dry run over proposed values. Useful for 'what would go out', and
    structurally unable to go out."""
    return _render(contract, proposed_records(conn, sku_id), DryRunRender)


def render_for_submit(conn, contract, sku_id=None):
    """Render from approved current records only."""
    return _render(contract, approved_records(conn, sku_id), ApprovedRender)


# ---------------- the submit boundary ----------------

def submission_payload(render, conn, contract):
    """The only way rendered rows become submittable.

    Two independent guards. First the type: a DryRunRender is refused outright,
    so a preview cannot reach here whatever the caller intended. Then the data:
    every row is re-checked against current_records, so an ApprovedRender built
    from a stale connection or a hand-made object still cannot smuggle an
    unapproved value through.
    """
    if not isinstance(render, ApprovedRender):
        raise TypeError(
            f"{type(render).__name__} cannot be submitted. Only an "
            f"ApprovedRender, produced by render_for_submit, may reach the "
            f"submit path.")

    sku_field = next((f for f in contract.get("fields", [])
                      if f.get("source_field") == "sku_id"), None)
    if sku_field is None:
        raise ValueError(
            f"contract {contract.get('target')} has no sku_id field, so rows "
            f"cannot be traced back to approved records")
    key = sku_field["target_field"]

    approved = approved_records(conn)
    unverifiable = [row.get(key) for row in render.rows
                    if row.get(key) not in approved]
    if unverifiable:
        raise ValueError(
            f"{len(unverifiable)} rendered row(s) do not trace to an approved "
            f"current record: {unverifiable[:5]}")
    return render.rows
