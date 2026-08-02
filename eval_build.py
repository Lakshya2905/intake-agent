"""Build the FROZEN held-out eval set. Run once; never regenerate casually.
Ground truth is captured from clean values BEFORE messiness (blanks, unit
conversion, rounding) is injected into the input files. A manifest of file
hashes makes 'frozen' verifiable.

Seed differs from synth_data.py so the eval set is genuinely held out.
"""
import hashlib
import json
import random
import pandas as pd
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))
from classifier import classify_tier

random.seed(7)  # held-out seed, distinct from dev data (seed 42)
EVAL = Path(__file__).parent / "eval"
INC = EVAL / "incoming"
INC.mkdir(parents=True, exist_ok=True)

BOUNDARY_CASES = [
    (0.97, 13.6), (1.02, 13.8), (0.99, 14.2),
    (19.5, 17.4), (20.3, 17.7), (19.9, 18.3),
    (49.2, 23.4), (50.6, 23.9), (49.9, 24.4),
    (47.5, 59.0), (47.5, 61.2), (48.5, 59.8),
    (146.0, 99.0), (151.5, 101.0), (149.5, 100.5),
]

ADJ = ["North", "Delta", "Atlas", "Nova", "Core", "Apex", "Zen", "Iron", "Sol", "Vero"]
NOUN = ["Gasket", "Rotor", "Casing", "Spool", "Clip", "Duct", "Lens", "Rail", "Hub", "Plate"]


def base_item(i, vendor):
    w = round(random.uniform(0.2, 160), 2)
    l = round(random.uniform(2, 110), 1)
    return {"sku": f"{vendor}-{2000+i}",
            "desc": f"{random.choice(ADJ)} {random.choice(NOUN)} {random.randint(1,99)}",
            "weight_lb": w, "length_in": l,
            "width_in": round(l * random.uniform(0.3, 0.9), 1),
            "height_in": round(l * random.uniform(0.2, 0.7), 1),
            "upc": random.choice([6, 12, 24, 48]),
            "monthly": random.randint(5, 8000),
            "temp": random.choices(["ambient", "chilled", "frozen"], [0.8, 0.15, 0.05])[0],
            "haz": random.choices(["N", "Y"], [0.95, 0.05])[0]}


def build_items(vendor, n):
    items = [base_item(i, vendor) for i in range(n)]
    for j, (w, l) in enumerate(BOUNDARY_CASES):
        it = base_item(n + j, vendor)
        it["weight_lb"], it["length_in"] = w, l
        it["width_in"], it["height_in"] = round(l * 0.5, 1), round(l * 0.3, 1)
        items.append(it)
    return items


truth_rows = []
def record_truth(it, blanked_required):
    t = classify_tier(it["weight_lb"], it["length_in"], it["width_in"], it["height_in"])
    truth_rows.append({
        "sku_id": it["sku"], "true_weight_lb": it["weight_lb"],
        "true_tier": t["tier"], "true_near_boundary": t["near_boundary"],
        "true_monthly": it["monthly"],
        "expected_blocked": blanked_required,
    })


# ---- Vendor D: xlsx, metric, blanks in required fields for some rows ----
rows = []
for it in build_items("DDD", 55):
    blank_weight = random.random() < 0.07
    record_truth(it, blank_weight)
    rows.append({"Item Code": it["sku"], "Material Description": it["desc"],
                 "Net Weight (kg)": "" if blank_weight else round(it["weight_lb"] / 2.20462, 3),
                 "Length (cm)": round(it["length_in"] / 0.393701, 1),
                 "Width (cm)": round(it["width_in"] / 0.393701, 1),
                 "Height (cm)": round(it["height_in"] / 0.393701, 1),
                 "Pcs per Carton": it["upc"], "Monthly Demand": it["monthly"],
                 "Climate": it["temp"], "UN Class": it["haz"]})
pd.DataFrame(rows).to_excel(INC / "eval_vendorD.xlsx", index=False)

# ---- Vendor E: csv, imperial, yearly volume ----
rows = []
for it in build_items("EEE", 45):
    record_truth(it, False)
    rows.append({"PART NO": it["sku"], "ITEM NAME": it["desc"],
                 "UNIT WT": it["weight_lb"], "L": it["length_in"], "W": it["width_in"],
                 "H": it["height_in"], "YEARLY VOLUME": it["monthly"] * 12,
                 "HAZ FLAG": it["haz"]})
pd.DataFrame(rows).to_csv(INC / "eval_vendorE.csv", index=False)

# ---- WMS F: coded, mm, weekly ----
rows = []
for it in build_items("FFF", 40):
    record_truth(it, False)
    rows.append({"MATERIAL": it["sku"], "PROD_DESC": it["desc"],
                 "WGT": it["weight_lb"],
                 "LENGTH_MM": round(it["length_in"] / 0.0393701),
                 "WIDTH_MM": round(it["width_in"] / 0.0393701),
                 "HEIGHT_MM": round(it["height_in"] / 0.0393701),
                 "CASE QTY": it["upc"],
                 "UNITS PER WEEK": round(it["monthly"] / 4.345, 1),
                 "TEMP ZONE": it["temp"].upper()})
pd.DataFrame(rows).to_csv(INC / "eval_wmsF.csv", index=False)

# ---- answer key + frozen manifest ----
key = pd.DataFrame(truth_rows)
key.to_csv(EVAL / "answer_key.csv", index=False)

manifest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(INC.iterdir())}
manifest["answer_key.csv"] = hashlib.sha256((EVAL / "answer_key.csv").read_bytes()).hexdigest()
(EVAL / "FROZEN_MANIFEST.json").write_text(json.dumps(manifest, indent=2))

print(f"Frozen eval set: {len(key)} SKUs across 3 files")
print(f"  near-boundary (truth): {int(key.true_near_boundary.sum())}")
print(f"  expected blocked:      {int(key.expected_blocked.sum())}")
print("Manifest written. Do not regenerate without recording a version bump.")
