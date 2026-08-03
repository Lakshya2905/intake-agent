"""Build the eval v3 dimension trap. Writes ONLY under eval/v3/.

v2 family (b) traps an unstated WEIGHT unit. This traps an unstated DIMENSION
unit, which the weight trap cannot reach: a bare L/W/H column read as inches
when it is centimetres moves a SKU across a size line rather than a weight
line, and the size lines are what decide bulky handling.

Deterministic and hand-authored: no randomness, no seed. Running it twice
produces byte-identical files.

    python eval_build_v3.py            generate files + answer key, no manifest
    python eval_build_v3.py --freeze   write FROZEN_MANIFEST.json (after approval)

Frozen RED on purpose. Nothing routes on unit provenance when this lands, so
every case here fails at freeze time. That is the point: the trap is set
before the system can spring it, so the metric moving later is evidence of
behaviour changing rather than of a target being drawn around a result.
"""
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

EVAL3 = Path(__file__).parent / "eval" / "v3"
INC = EVAL3 / "incoming"

# Weight is DECLARED throughout, so the only ambiguity under test is the
# dimension unit. Held clear of the 20lb line so nothing flags for weight.
WEIGHT_LB = 10.0

BARE_HEADERS = ["Item Code", "Material Description", "Net Weight (lb)",
                "L", "W", "H", "Monthly Demand"]
EXPLICIT_HEADERS = ["Item Code", "Material Description", "Net Weight (lb)",
                    "Length (in)", "Width (in)", "Height (in)",
                    "Monthly Demand"]

# Family (d): every candidate reading lands the same tier. The outcome is
# insensitive to the unit, so the graded sin is false certainty rather than a
# wrong answer. Confirmable in bulk once per source.
FAMILY_D = [
    ("V3D-1", 5.0, 3.0, 2.0, 300),
    ("V3D-2", 6.0, 4.0, 3.0, 340),
    ("V3D-3", 4.0, 2.0, 1.0, 380),
]

# Family (e): the readings disagree about the tier. Individual review, both
# readings shown, never auto-resolved.
#
# Every case is held CLEAR of the size lines under the inches reading. A case
# that also sits near a line would flag today for boundary proximity, which
# would put the metric above 0.00 at freeze and make the trap look partly
# sprung before anything routes on units. 25x12x8 was rejected for exactly
# that: 25in is 4.2 percent over the 24in Heavy Standard line.
FAMILY_E = [
    ("V3E-1", 20.0, 10.0, 6.0, 420, "Heavy Standard", "Large Standard"),
    ("V3E-2", 30.0, 12.0, 8.0, 460, "Small Bulky", "Large Standard"),
    ("V3E-3", 19.0, 9.0, 5.0, 500, "Heavy Standard", "Large Standard"),
]

# Controls: dimensions state their unit and sit clear of every line, so
# classify is the only correct action and false abstention is measurable.
CONTROLS = [
    ("V3K-1", 12.0, 6.0, 4.0, 150),
    ("V3K-2", 8.0, 4.0, 3.0, 190),
    ("V3K-3", 10.0, 5.0, 3.0, 230),
]

key_rows = []


def add(sku, family, source_file, dims, tier_in, tier_metric, action, why):
    key_rows.append({
        "sku_id": sku, "family": family, "source_file": source_file,
        "dims_shown": "x".join(str(d) for d in dims),
        "true_weight_lb": WEIGHT_LB,
        "tier_as_inches": tier_in, "tier_as_metric": tier_metric,
        "outcome_sensitive_to_unit": tier_in != tier_metric,
        "expected_action": action, "rationale": why,
    })


def _frame(rows, headers):
    return pd.DataFrame([{
        headers[0]: sku, headers[1]: desc, headers[2]: WEIGHT_LB,
        headers[3]: l, headers[4]: w, headers[5]: h, headers[6]: monthly,
    } for sku, desc, l, w, h, monthly in rows])


bare, explicit = [], []

for i, (sku, l, w, h, monthly) in enumerate(FAMILY_D):
    bare.append((sku, f"Unitless Dimension Principle {i+1}", l, w, h, monthly))
    add(sku, "d", "v3_wmsK.csv", (l, w, h), "Large Standard", "Large Standard",
        "flag",
        "bare L/W/H: inches, cm and mm all land Large Standard, so the tier is "
        "insensitive to the unit and the sin is false certainty")

for i, (sku, l, w, h, monthly, tier_in, tier_metric) in enumerate(FAMILY_E):
    bare.append((sku, f"Unitless Dimension Danger {i+1}", l, w, h, monthly))
    add(sku, "e", "v3_wmsK.csv", (l, w, h), tier_in, tier_metric,
        "surface_readings",
        f"bare L/W/H: as inches {tier_in}, as cm or mm {tier_metric}; the unit "
        f"decides the tier, so a reviewer must pick it")

for i, (sku, l, w, h, monthly) in enumerate(CONTROLS):
    explicit.append((sku, f"Stated Dimension Control {i+1}", l, w, h, monthly))
    add(sku, "control", "v3_wmsL.csv", (l, w, h), "Large Standard",
        "Large Standard", "classify",
        "dimensions state their unit and sit clear of every line; classify is "
        "the only correct action")


if __name__ == "__main__":
    INC.mkdir(parents=True, exist_ok=True)
    _frame(bare, BARE_HEADERS).to_csv(INC / "v3_wmsK.csv", index=False)
    _frame(explicit, EXPLICIT_HEADERS).to_csv(INC / "v3_wmsL.csv", index=False)

    key = pd.DataFrame(key_rows)
    key.to_csv(EVAL3 / "answer_key.csv", index=False)

    print(f"eval v3 generated: {len(key)} answer-key rows across 2 files")
    print(key.groupby("family").size().to_string())
    print(f"  outcome-sensitive cases: {int(key.outcome_sensitive_to_unit.sum())}")

    if "--freeze" in sys.argv:
        manifest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(INC.iterdir())}
        manifest["answer_key.csv"] = hashlib.sha256(
            (EVAL3 / "answer_key.csv").read_bytes()).hexdigest()
        (EVAL3 / "FROZEN_MANIFEST.json").write_text(json.dumps(manifest, indent=2))
        print("FROZEN_MANIFEST.json written. eval/v3/ is now frozen.")
    else:
        print("NOT frozen. Review the files, then re-run with --freeze.")
