"""Unit ambiguity configuration loader. Plain functions, no decisions yet.

Slice 1 of docs/unit_ambiguity_spec.md covers DETECTION only: whether a
column's unit was stated or assumed. Nothing routes on that yet, and nothing
here caps a confidence or picks a reading. Those are later slices, and their
values live in config/units.yaml so the shape can be reviewed first.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
DEFAULT_CONFIG = ROOT / "config" / "units.yaml"

_CACHE = {}


def load_config(path=DEFAULT_CONFIG):
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = yaml.safe_load(Path(path).read_text())
    return _CACHE[key]


def config_version(cfg=None):
    return (cfg or load_config()).get("version")


def confidence_cap(unit_source, cfg=None):
    """The ceiling for a given unit provenance, or None for uncapped.

    An unknown provenance caps at the strictest value rather than passing
    through: a provenance nobody has classified is not evidence of knowledge.
    """
    caps = (cfg or load_config()).get("confidence_caps") or {}
    if unit_source in caps:
        return caps[unit_source]
    return min((c for c in caps.values() if c is not None), default=None)


def candidate_units(field, cfg=None):
    """Unit readings worth testing for a field, as {unit: multiplier}."""
    return ((cfg or load_config()).get("candidate_units") or {}).get(field, {})


# ---------------- consequence routing ----------------

DIM_FIELDS = ("unit_length_in", "unit_width_in", "unit_height_in")
WEIGHT_FIELD = "unit_weight_lb"

# Severity vocabulary shared with severity.py, so a unit card and a change card
# speak the same language to the review UI.
LOW = "LOW"
INDIVIDUAL = "INDIVIDUAL"

REASON_INSENSITIVE = "unit_assumed_outcome_insensitive"
REASON_SENSITIVE = "unit_assumed_outcome_sensitive"


def assumed_fields(flags):
    """The fields a row's validation flags mark as unit-assumed."""
    if not flags:
        return []
    return sorted(part.split(":", 1)[1] for part in str(flags).split(";")
                  if part.startswith("unit_assumed:"))


def candidate_tiers(record, assumed, cfg=None):
    """Tier under every combination of candidate units for the assumed fields.

    Dimensions move together: if L, W and H are all bare, they share one unit,
    so testing them independently would invent readings no source would ever
    produce. Weight is its own group.
    """
    from classifier import classify_tier
    cfg = cfg or load_config()
    assumed = set(assumed)

    weights = (candidate_units(WEIGHT_FIELD, cfg) if WEIGHT_FIELD in assumed
               else {None: 1.0})
    dims = (candidate_units("unit_length_in", cfg)
            if assumed & set(DIM_FIELDS) else {None: 1.0})

    try:
        base = [float(record.get(WEIGHT_FIELD)),
                float(record.get("unit_length_in")),
                float(record.get("unit_width_in")),
                float(record.get("unit_height_in"))]
    except (TypeError, ValueError):
        return {}

    out = {}
    for w_unit, w_mult in weights.items():
        for d_unit, d_mult in dims.items():
            tier = classify_tier(base[0] * w_mult, base[1] * d_mult,
                                 base[2] * d_mult, base[3] * d_mult)["tier"]
            label = ", ".join(part for part in
                              (f"weight {w_unit}" if w_unit else None,
                               f"dims {d_unit}" if d_unit else None) if part)
            out[label or "as read"] = tier
    return out


def route(record, assumed, cfg=None):
    """Severity for one unit-assumed record, decided by consequence.

    Ambiguity is only dangerous when the candidate readings disagree about the
    outcome. When they agree, the assumption is still worth stating but costs
    a reviewer nothing to confirm in bulk.
    """
    tiers = candidate_tiers(record, assumed, cfg)
    distinct = {t for t in tiers.values() if t}
    sensitive = len(distinct) > 1
    return {
        "severity": INDIVIDUAL if sensitive else LOW,
        "reasons": [REASON_SENSITIVE if sensitive else REASON_INSENSITIVE],
        "outcome_sensitive": sensitive,
        "tiers": tiers,
        "assumed_fields": sorted(assumed),
    }


def annotate_unit_assumptions(df, unit_sources_by_file):
    """Append unit_assumed:<field> to validation_flags.

    This is what makes AUTO-OK unreachable for an assumed unit BY
    CONSTRUCTION rather than by threshold: review_status is computed from
    validation_flags, so a row carrying one can only be NEEDS REVIEW or
    BLOCKED. No confidence number is consulted and no cutoff can be tuned to
    let one through.
    """
    if df.empty or not unit_sources_by_file:
        return df
    assumed_by_file = {
        source: sorted(f for f, provenance in (fields or {}).items()
                       if provenance == "assumed")
        for source, fields in unit_sources_by_file.items()}
    if not any(assumed_by_file.values()):
        return df

    df = df.copy()
    if "validation_flags" not in df.columns:
        df["validation_flags"] = ""

    def mark(row):
        existing = row.get("validation_flags") or ""
        fields = assumed_by_file.get(row.get("source_file")) or []
        # only mark fields this row actually carries a value for
        present = [f for f in fields if row.get(f) is not None
                   and row.get(f) == row.get(f)]
        if not present:
            return existing
        added = ";".join(f"unit_assumed:{f}" for f in present)
        return f"{existing};{added}" if existing else added

    df["validation_flags"] = df.apply(mark, axis=1)
    return df


def ambiguity_cards(records, cfg=None):
    """Split unit-assumed records into grouped confirmations and individual
    cards.

    Outcome-insensitive rows group into ONE card per source and field set:
    the assumption is identical across them and confirming it once is the
    whole decision. Outcome-sensitive rows are elevated out of the group and
    rendered individually with every reading shown, because there the unit
    picks the answer.
    """
    cfg = cfg or load_config()
    groups, individual = {}, []
    for record in records:
        assumed = assumed_fields(record.get("validation_flags"))
        if not assumed:
            continue
        verdict = route(record, assumed, cfg)
        entry = {**{k: record.get(k) for k in
                    ("sku_id", "source_file", "description", "tier",
                     "unit_weight_lb", "unit_length_in", "unit_width_in",
                     "unit_height_in")},
                 **verdict}
        if verdict["outcome_sensitive"]:
            individual.append(entry)
        else:
            key = (record.get("source_file"), tuple(assumed))
            groups.setdefault(key, []).append(entry)

    group_cards = [{
        "source_file": source,
        "assumed_fields": list(fields),
        "members": members,
        "count": len(members),
        "tiers": members[0]["tiers"],
    } for (source, fields), members in sorted(
        groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))]
    return {"groups": group_cards, "individual": individual}


def group_label(card):
    """The one-line summary the spec asks a grouped confirmation to render."""
    fields = ", ".join(f.replace("unit_", "").replace("_lb", "").replace("_in", "")
                       for f in card["assumed_fields"])
    return (f"{card['source_file']}: {fields}, {card['count']} records, "
            f"confirm once")
