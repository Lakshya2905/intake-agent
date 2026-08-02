"""Extract and normalize: map arbitrary source headers to the canonical schema
with a confidence score per mapping, and convert units to canonical.
Plain testable functions; no LLM required for the core path. An optional LLM
fallback hook is stubbed at the bottom for headers below the confidence floor.
"""
import re
from difflib import SequenceMatcher
import pandas as pd
from schema import HEADER_SYNONYMS, UNIT_CONVERSIONS, CANONICAL_FIELDS


def _norm(h):
    return re.sub(r"[^a-z0-9 ]", " ", str(h).lower()).strip()


def _similarity(a, b):
    return SequenceMatcher(None, a, b).ratio()


def score_header(header):
    """Return (best_field, confidence, unit_note, multiplier) for one source header."""
    h = _norm(header)
    best_field, best_score = None, 0.0
    for field, synonyms in HEADER_SYNONYMS.items():
        for syn in synonyms:
            s = _similarity(h, syn)
            # exact token containment bonus, e.g. 'unit weight kg' contains 'unit weight'
            if syn in h or h in syn:
                s = max(s, 0.90 if h != syn else 1.0)
            if s > best_score:
                best_field, best_score = field, s
    # unit detection from the raw header text
    unit_note, mult = None, 1.0
    for token, (note, m) in UNIT_CONVERSIONS.items():
        if re.search(rf"\b{token}\b", h) or h.endswith(f"_{token}") or f"({token})" in str(header).lower():
            unit_note, mult = note, m
            break
    return best_field, round(best_score, 3), unit_note, mult


def map_headers(columns, confidence_floor=0.55):
    """Map all source columns. Returns mapping dict and lists of issues.
    mapping: source_col -> {field, confidence, unit_note, multiplier}
    One canonical field can win only one column (highest confidence keeps it).
    """
    scored = {}
    for col in columns:
        field, conf, note, mult = score_header(col)
        scored[col] = {"field": field, "confidence": conf,
                       "unit_note": note, "multiplier": mult}

    # resolve collisions: same canonical field claimed by multiple columns
    by_field = {}
    for col, info in scored.items():
        f = info["field"]
        if f is None or info["confidence"] < confidence_floor:
            info["field"] = None
            continue
        if f not in by_field or info["confidence"] > scored[by_field[f]]["confidence"]:
            if f in by_field:
                scored[by_field[f]]["field"] = None  # demote the loser
                scored[by_field[f]]["collision"] = f
            by_field[f] = col
        else:
            info["field"] = None
            info["collision"] = f

    unmapped = [c for c, i in scored.items() if i["field"] is None]
    missing_required = [f for f in CANONICAL_FIELDS
                        if CANONICAL_FIELDS[f][0] and f not in by_field]
    return scored, unmapped, missing_required


def extract(df, source_name, confidence_floor=0.55):
    """Return (canonical_df, mapping_report). Values converted to canonical units."""
    mapping, unmapped, missing_required = map_headers(df.columns, confidence_floor)
    out = pd.DataFrame()
    notes = {}
    for col, info in mapping.items():
        f = info["field"]
        if f is None:
            continue
        series = df[col]
        if info["multiplier"] != 1.0:
            series = pd.to_numeric(series, errors="coerce") * info["multiplier"]
            notes[f] = info["unit_note"]
        out[f] = series
    # numeric coercion for measurement fields
    for f in ["unit_weight_lb", "unit_length_in", "unit_width_in", "unit_height_in",
              "units_per_case", "case_weight_lb", "cases_per_pallet",
              "monthly_outbound", "storage_sqft"]:
        if f in out.columns:
            out[f] = pd.to_numeric(out[f], errors="coerce").round(3)
    out["source_file"] = source_name
    # Spreadsheet row number for provenance: header is row 1, so the first
    # data row is 2. This is what lets an observation name its own cell.
    out["source_row"] = range(2, len(out) + 2)
    field_columns = {i["field"]: col for col, i in mapping.items()
                     if i["field"] is not None}
    report = {
        "source": source_name,
        "mapping": {c: {k: v for k, v in i.items()} for c, i in mapping.items()},
        "field_columns": field_columns,
        "field_confidence": {i["field"]: i["confidence"]
                             for col, i in mapping.items() if i["field"]},
        "unit_conversions": notes,
        "unmapped_columns": unmapped,
        "missing_required_fields": missing_required,
        "rows": len(out),
    }
    return out, report


def llm_fallback_mapping(unmapped_columns, sample_values):
    """Stub: for headers the deterministic matcher can't place, call an LLM with
    the header plus a few sample values and ask for a canonical field + confidence.
    Kept out of the core path so autonomy claims stay verifiable in plain code.
    """
    raise NotImplementedError("Wire to Claude API when deploying; not needed for synthetic demo.")
