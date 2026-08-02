"""Validate (flag, never fix) and classify (size tier x velocity band)
with explicit boundary detection. All logic in plain testable functions.
"""
import pandas as pd

# ---------------- Validation ----------------

def validate_row(row):
    flags = []
    if pd.isna(row.get("sku_id")) or str(row.get("sku_id")).strip() == "":
        flags.append("missing:sku_id")
    for f in ["unit_weight_lb", "unit_length_in", "unit_width_in",
              "unit_height_in", "monthly_outbound"]:
        v = row.get(f)
        if pd.isna(v):
            flags.append(f"missing:{f}")
        elif v <= 0:
            flags.append(f"nonpositive:{f}")
    w = row.get("unit_weight_lb")
    if pd.notna(w) and w > 500:
        flags.append("range:weight_over_500lb")
    l = row.get("unit_length_in")
    if pd.notna(l) and l > 200:
        flags.append("range:length_over_200in")
    # internal consistency: case weight should exceed unit weight if both present
    cw, upc = row.get("case_weight_lb"), row.get("units_per_case")
    if pd.notna(cw) and pd.notna(w) and pd.notna(upc) and upc >= 1 and cw < w:
        flags.append("inconsistent:case_lighter_than_unit")
    return flags


def validate(df):
    df = df.copy()
    df["validation_flags"] = df.apply(lambda r: ";".join(validate_row(r)), axis=1)
    df["blocked"] = df["validation_flags"].str.contains("missing:sku_id|missing:unit_weight|missing:unit_length|missing:unit_width|missing:unit_height|missing:monthly", regex=True)
    return df


# ---------------- Size tiers (public Amazon-style standard) ----------------
# (name, max_weight_lb, max_longest_in, max_length_plus_girth_in)
TIERS = [
    ("Small Standard", 1,    14,   130),
    ("Large Standard", 20,   18,   130),
    ("Heavy Standard", 50,   24,   130),
    ("Small Bulky",    50,   60,   130),
    ("Large Bulky",    150,  108,  165),
    ("Extra-Large",    None, None, None),
]


def sku_metrics(weight, l, w, h):
    dims = sorted([d for d in [l, w, h] if pd.notna(d)], reverse=True)
    if len(dims) < 3 or pd.isna(weight):
        return None
    longest = dims[0]
    girth = 2 * (dims[1] + dims[2])
    return {"weight": weight, "longest": longest, "length_plus_girth": longest + girth}


def classify_tier(weight, l, w, h, boundary_margin=0.05):
    """Return dict with tier, confidence, boundary flag and reason.
    boundary_margin: fraction of a threshold within which we flag for review.
    Confidence = 1 - proximity of the closest binding threshold (floor 0.5).
    """
    m = sku_metrics(weight, l, w, h)
    if m is None:
        return {"tier": None, "confidence": 0.0, "near_boundary": True,
                "reason": "insufficient measurements"}

    chosen, alt = None, None
    for i, (name, mw, ml, mg) in enumerate(TIERS):
        fits = ((mw is None or m["weight"] <= mw) and
                (ml is None or m["longest"] <= ml) and
                (mg is None or m["length_plus_girth"] <= mg))
        if fits:
            chosen = (i, name, mw, ml, mg)
            break

    i, name, mw, ml, mg = chosen
    # proximity to every threshold that defines this tier's edges
    proximities = []
    reasons = []
    checks = [("weight", m["weight"], mw), ("longest side", m["longest"], ml),
              ("length+girth", m["length_plus_girth"], mg)]
    for label, val, limit in checks:
        if limit is None:
            continue
        prox = abs(limit - val) / limit
        if prox <= boundary_margin:
            reasons.append(f"{label} {val:.1f} within {boundary_margin:.0%} of {limit} line")
            # what would it be on the other side?
            alt = TIERS[min(i + 1, len(TIERS) - 1)][0]
        proximities.append(prox)
    # also check the previous tier's limits (just missed a smaller tier?)
    if i > 0:
        pname, pmw, pml, pmg = TIERS[i - 1]
        for label, val, limit in [("weight", m["weight"], pmw),
                                  ("longest side", m["longest"], pml),
                                  ("length+girth", m["length_plus_girth"], pmg)]:
            if limit is None:
                continue
            if val > limit and (val - limit) / limit <= boundary_margin:
                reasons.append(f"{label} {val:.1f} just over {pname} line at {limit}")
                proximities.append((val - limit) / limit)
                alt = pname
    near = len(reasons) > 0
    if near:
        # closer to the line = lower confidence; range 0.50 (on the line) to 0.75
        closest = min(proximities) if proximities else 0
        conf = round(0.5 + min(closest / boundary_margin, 1.0) * 0.25, 3)
    else:
        # clear of every line; farther = higher, capped at 0.99
        closest = min(proximities) if proximities else 0.15
        conf = min(0.99, round(0.80 + closest * 1.0, 3))
    return {"tier": name, "confidence": conf, "near_boundary": near,
            "alt_tier": alt if near else None,
            "reason": "; ".join(reasons) if reasons else "clear of all boundaries",
            **{k: round(v, 1) for k, v in m.items()}}


# ---------------- Velocity bands ----------------

def velocity_band(monthly, fast_cut, slow_cut):
    if pd.isna(monthly):
        return None
    if monthly >= fast_cut:
        return "Fast"
    if monthly <= slow_cut:
        return "Slow"
    return "Medium"


def classify(df, boundary_margin=0.05):
    df = df.copy()
    vols = df["monthly_outbound"].dropna()
    fast_cut = vols.quantile(0.67) if len(vols) else 0
    slow_cut = vols.quantile(0.33) if len(vols) else 0
    results = df.apply(lambda r: classify_tier(
        r.get("unit_weight_lb"), r.get("unit_length_in"),
        r.get("unit_width_in"), r.get("unit_height_in"),
        boundary_margin), axis=1)
    for key in ["tier", "confidence", "near_boundary", "alt_tier", "reason"]:
        df[key] = [r.get(key) for r in results]
    df["velocity_band"] = df["monthly_outbound"].apply(
        lambda v: velocity_band(v, fast_cut, slow_cut))
    df["handling_group"] = df.apply(
        lambda r: f"{r['tier']} / {r['velocity_band']}"
        if pd.notna(r["tier"]) and r["velocity_band"] else None, axis=1)
    df["review_status"] = df.apply(
        lambda r: "BLOCKED" if r["blocked"]
        else ("NEEDS REVIEW" if r["near_boundary"] or r["validation_flags"]
              else "AUTO-OK PENDING APPROVAL"), axis=1)
    return df, {"fast_cut": float(fast_cut), "slow_cut": float(slow_cut)}
