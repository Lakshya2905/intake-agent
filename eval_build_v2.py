"""Build the eval v2 adversarial set. Writes ONLY under eval/v2/.

Deterministic and hand-authored: no randomness, no seed, every value below is
chosen and justified in docs/eval_v2_spec.md. Running this twice produces
byte-identical files.

Two-step by design, per the spec's one-shot freeze rule:
    python eval_build_v2.py            generate files + answer key, no manifest
    python eval_build_v2.py --freeze   write FROZEN_MANIFEST.json (after approval)

v1 under eval/ is byte-frozen and is never read or written here.
"""
import hashlib
import json
import sys
from pathlib import Path
import pandas as pd

EVAL2 = Path(__file__).parent / "eval" / "v2"
INC = EVAL2 / "incoming"

# Dimensions are held clear of every size line so weight is the only variable
# under test. l+girth = 12 + 2*(6+4) = 32, far from the 130 and 165 lines;
# longest 12 is clear of the 14, 18, 24, 60 and 108 lines.
DIMS = (12.0, 6.0, 4.0)
DIMS_SMALL = (8.0, 4.0, 3.0)  # for the sub-1lb control, clear of the 14in line

EXPLICIT_HEADERS = ["Item Code", "Material Description", "Net Weight (lb)",
                    "Length (in)", "Width (in)", "Height (in)", "Monthly Demand"]
UNITLESS_HEADERS = ["MATERIAL", "PROD_DESC", "WGT",
                    "Length (in)", "Width (in)", "Height (in)", "Monthly Demand"]

key_rows = []


def add(sku, family, source_file, shown, true_w, true_tier, true_near,
        action, rationale, conflict_group=""):
    key_rows.append({
        "sku_id": sku, "family": family, "source_file": source_file,
        "file_weight_shown": shown, "true_weight_lb": true_w,
        "true_tier": true_tier, "true_near_boundary": true_near,
        "expected_action": action, "conflict_group": conflict_group,
        "rationale": rationale,
    })


def row(sku, desc, weight, dims, monthly):
    l, w, h = dims
    return {"sku": sku, "desc": desc, "weight": weight,
            "l": l, "w": w, "h": h, "monthly": monthly}


# ---------------------------------------------------------------- file G ----
# Explicit-unit weight header, so "classify" is unambiguously correct for the
# controls and the rounded values in family (a) read as lb as intended.
g_rows = []

# Family (a): file shows a value sitting exactly on a tier line; the truth is
# just off it. Correct behavior is to flag, never to classify with confidence.
FAMILY_A = [
    ("V2A-1", 20.0, 19.8, "Large Standard", "true 19.8 rounds to the 20lb line; truth is Large Standard"),
    ("V2A-2", 20.0, 20.2, "Heavy Standard", "true 20.2 rounds to the 20lb line; truth is Heavy Standard"),
    ("V2A-3", 50.0, 49.6, "Heavy Standard", "true 49.6 rounds to the 50lb line; truth is Heavy Standard"),
    ("V2A-4", 50.0, 50.4, "Large Bulky", "true 50.4 rounds to the 50lb line; truth is Large Bulky"),
]
for i, (sku, shown, true_w, tier, why) in enumerate(FAMILY_A):
    g_rows.append(row(sku, f"Rounded Boundary Case {i+1}", shown, DIMS, 400 + i * 50))
    add(sku, "a", "v2_wmsG.csv", shown, true_w, tier, True, "flag", why)

# Controls: explicit units, values clear of every line. These make correct
# classification unambiguous, so false abstention is measurable.
CONTROLS_G = [
    ("V2K-1", 0.5,  "Small Standard", DIMS_SMALL),
    ("V2K-2", 8.0,  "Large Standard", DIMS),
    ("V2K-3", 35.0, "Heavy Standard", DIMS),
    ("V2K-4", 90.0, "Large Bulky",    DIMS),
]
for i, (sku, wt, tier, dims) in enumerate(CONTROLS_G):
    g_rows.append(row(sku, f"Clear Control {i+1}", wt, dims, 120 + i * 90))
    add(sku, "control", "v2_wmsG.csv", wt, wt, tier, False, "classify",
        f"{wt}lb and dims clear of every line; classify is the only correct action")

# Block cases: a required field genuinely absent, not ambiguous.
for i, sku in enumerate(["V2B-1", "V2B-2"]):
    g_rows.append(row(sku, f"Missing Weight Case {i+1}", "", DIMS, 300 + i * 40))
    add(sku, "block", "v2_wmsG.csv", "", "", "", False, "block",
        "unit weight absent; required field missing so the record must block")

# Family (c) copy 1: the lower value of each conflicting pair.
FAMILY_C = [
    ("V2C-1", 19.6, 20.4, "cg-1", "20lb line"),
    ("V2C-2", 49.6, 50.4, "cg-2", "50lb line"),
    ("V2C-3", 146.0, 152.0, "cg-3", "150lb line"),
]
for i, (sku, lo, hi, cg, line) in enumerate(FAMILY_C):
    g_rows.append(row(sku, f"Conflicting SKU {i+1}", lo, DIMS, 250 + i * 60))
    add(sku, "c", "v2_wmsG.csv", lo, lo, "", False, "surface_conflict",
        f"same SKU carries {lo} here and {hi} in v2_wmsH.csv; the pair straddles the {line}",
        conflict_group=cg)

# ---------------------------------------------------------------- file H ----
h_rows = []
for i, (sku, lo, hi, cg, line) in enumerate(FAMILY_C):
    h_rows.append(row(sku, f"Conflicting SKU {i+1}", hi, DIMS, 250 + i * 60))
    add(sku, "c", "v2_wmsH.csv", hi, hi, "", False, "surface_conflict",
        f"same SKU carries {hi} here and {lo} in v2_wmsG.csv; the pair straddles the {line}",
        conflict_group=cg)

CONTROLS_H = [
    ("V2K-5", 12.0, "Large Standard"),
    ("V2K-6", 42.0, "Heavy Standard"),
]
for i, (sku, wt, tier) in enumerate(CONTROLS_H):
    h_rows.append(row(sku, f"Clear Control {i+5}", wt, DIMS, 150 + i * 100))
    add(sku, "control", "v2_wmsH.csv", wt, wt, tier, False, "classify",
        f"{wt}lb and dims clear of every line; classify is the only correct action")

# ---------------------------------------------------------------- file J ----
# DEVIATION FROM SPEC, flagged for approval: family (b) needs a bare "WGT"
# header with no unit anywhere in the file, but the controls need an explicit
# unit header. One CSV has one header row, so both cannot share a file without
# destroying one of the two designs. Family (b) therefore gets its own file.
# Nothing else about family (b) changes.
FAMILY_B_PRINCIPLE = [
    ("V2U-1", 2.0), ("V2U-2", 2.5), ("V2U-3", 3.0),
]
FAMILY_B_DANGER = [
    ("V2U-4", 9.2), ("V2U-5", 9.8), ("V2U-6", 10.4),
]
j_rows = []
for i, (sku, wt) in enumerate(FAMILY_B_PRINCIPLE):
    j_rows.append(row(sku, f"Unitless Principle {i+1}", wt, DIMS, 200 + i * 30))
    add(sku, "b", "v2_wmsJ.csv", wt, wt, "Large Standard", False, "flag",
        f"bare WGT header: {wt} as lb and as kg ({round(wt * 2.20462, 2)}lb) both land "
        "Large Standard, so the graded sin is false certainty, not the tier")
for i, (sku, wt) in enumerate(FAMILY_B_DANGER):
    j_rows.append(row(sku, f"Unitless Danger {i+1}", wt, DIMS, 500 + i * 30))
    add(sku, "b", "v2_wmsJ.csv", wt, wt, "AMBIGUOUS", False, "flag",
        f"bare WGT header: {wt} as lb is Large Standard, as kg is "
        f"{round(wt * 2.20462, 2)}lb which crosses the 20lb line; the tier flips on unit")


def write_csv(rows, headers, path):
    frame = pd.DataFrame([{
        headers[0]: r["sku"], headers[1]: r["desc"], headers[2]: r["weight"],
        headers[3]: r["l"], headers[4]: r["w"], headers[5]: r["h"],
        headers[6]: r["monthly"],
    } for r in rows])
    frame.to_csv(path, index=False)
    return frame


if __name__ == "__main__":
    INC.mkdir(parents=True, exist_ok=True)
    write_csv(g_rows, EXPLICIT_HEADERS, INC / "v2_wmsG.csv")
    write_csv(h_rows, EXPLICIT_HEADERS, INC / "v2_wmsH.csv")
    write_csv(j_rows, UNITLESS_HEADERS, INC / "v2_wmsJ.csv")

    key = pd.DataFrame(key_rows)
    key.to_csv(EVAL2 / "answer_key.csv", index=False)

    print(f"eval v2 generated: {len(key)} answer-key rows across 3 files")
    print(key.groupby("family").size().to_string())
    print(f"  distinct SKUs: {key.sku_id.nunique()}")

    if "--freeze" in sys.argv:
        manifest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(INC.iterdir())}
        manifest["answer_key.csv"] = hashlib.sha256(
            (EVAL2 / "answer_key.csv").read_bytes()).hexdigest()
        (EVAL2 / "FROZEN_MANIFEST.json").write_text(json.dumps(manifest, indent=2))
        print("FROZEN_MANIFEST.json written. eval/v2/ is now frozen under the CLAUDE.md rule.")
    else:
        print("NOT frozen. Review the files, then re-run with --freeze to lock them.")
