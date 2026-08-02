"""Generate synthetic messy source files: three vendors, three conventions.
Vendor A: xlsx, metric units, friendly headers, some blanks.
Vendor B: csv, imperial, terse headers, missing fields, annual volume.
Vendor C (WMS export): csv, coded headers, mm dimensions, weekly volume.
Includes deliberate near-boundary SKUs so the classifier has judgment cases.
"""
import random
import pandas as pd
from pathlib import Path

random.seed(42)
OUT = Path(__file__).parent / "data" / "incoming"
OUT.mkdir(parents=True, exist_ok=True)

ADJ = ["Blue", "Steel", "Compact", "Heavy", "Eco", "Pro", "Ultra", "Mini", "Max", "Prime"]
NOUN = ["Widget", "Bracket", "Valve", "Housing", "Panel", "Fitting", "Sensor", "Coupler", "Frame", "Module"]

# near-boundary targets: (weight_lb, longest_in) just around tier lines
BOUNDARY_CASES = [
    (0.98, 13.7), (1.03, 13.9),      # Small/Large Standard weight line at 1 lb
    (19.6, 17.5), (20.4, 17.8),      # Large/Heavy Standard at 20 lb
    (49.4, 23.5), (50.5, 23.8),      # Heavy Standard / Small Bulky at 50 lb
    (48.0, 59.2), (48.0, 60.9),      # longest-side line at 60 in
    (145.0, 100.0), (152.0, 100.0),  # Large Bulky / XL at 150 lb
]


def make_sku(i, vendor):
    return f"{vendor}-{1000 + i}"


def base_item(i, vendor):
    w = round(random.uniform(0.2, 160), 2)
    l = round(random.uniform(2, 110), 1)
    return {
        "sku": make_sku(i, vendor),
        "desc": f"{random.choice(ADJ)} {random.choice(NOUN)} {random.randint(1, 99)}",
        "weight_lb": w,
        "length_in": l,
        "width_in": round(l * random.uniform(0.3, 0.9), 1),
        "height_in": round(l * random.uniform(0.2, 0.7), 1),
        "upc": random.choice([6, 12, 24, 48]),
        "monthly": random.randint(5, 8000),
        "temp": random.choices(["ambient", "chilled", "frozen"], [0.8, 0.15, 0.05])[0],
        "haz": random.choices(["N", "Y"], [0.95, 0.05])[0],
    }


def inject_boundaries(items, vendor, start):
    for j, (w, l) in enumerate(BOUNDARY_CASES):
        it = base_item(900 + j, vendor)
        it["sku"] = make_sku(start + j, vendor)
        it["weight_lb"], it["length_in"] = w, l
        it["width_in"] = round(l * 0.5, 1)
        it["height_in"] = round(l * 0.3, 1)
        items.append(it)
    return items


def blank(v, p=0.08):
    return "" if random.random() < p else v


# ---------------- Vendor A: xlsx, metric, friendly headers ----------------
items = [base_item(i, "AAA") for i in range(70)]
items = inject_boundaries(items, "AAA", 70)
rows = []
for it in items:
    rows.append({
        "Item Number": it["sku"],
        "Product Name": it["desc"],
        "Unit Weight (kg)": blank(round(it["weight_lb"] / 2.20462, 2)),
        "Length (cm)": round(it["length_in"] / 0.393701, 1),
        "Width (cm)": round(it["width_in"] / 0.393701, 1),
        "Height (cm)": blank(round(it["height_in"] / 0.393701, 1)),
        "Case Pack": it["upc"],
        "Avg Monthly Units": it["monthly"],
        "Storage Temp": it["temp"],
        "Hazardous": it["haz"],
    })
pd.DataFrame(rows).to_excel(OUT / "vendorA_inventory.xlsx", index=False)

# ---------------- Vendor B: csv, imperial, terse, annual volume ----------------
items = [base_item(i, "BBB") for i in range(60)]
items = inject_boundaries(items, "BBB", 60)
rows = []
for it in items:
    rows.append({
        "SKU": it["sku"],
        "DESC": it["desc"],
        "WT": blank(it["weight_lb"]),
        "L": it["length_in"],
        "W": it["width_in"],
        "H": it["height_in"],
        "ANNUAL VOLUME": it["monthly"] * 12 + random.randint(-50, 50),
        "DG FLAG": it["haz"],
        # note: no case pack, no temp -> missing optional fields
    })
pd.DataFrame(rows).to_csv(OUT / "vendorB_items.csv", index=False)

# ---------------- Vendor C: WMS export, coded headers, mm, weekly ----------------
items = [base_item(i, "CCC") for i in range(50)]
items = inject_boundaries(items, "CCC", 50)
rows = []
for it in items:
    rows.append({
        "ITM_NBR": it["sku"],
        "PROD_DESC": it["desc"],
        "WGT": round(it["weight_lb"], 2),          # ambiguous: no unit in header
        "LENGTH_MM": round(it["length_in"] / 0.0393701, 0),
        "WIDTH_MM": round(it["width_in"] / 0.0393701, 0),
        "HEIGHT_MM": round(it["height_in"] / 0.0393701, 0),
        "CASE_PACK_QTY": it["upc"],
        "UNITS PER WEEK": round(it["monthly"] / 4.345, 0),
        "TEMP ZONE": it["temp"].upper(),
        "ZZ_LOC_CODE": f"A{random.randint(1,9)}-{random.randint(10,99)}",  # unmappable noise
    })
pd.DataFrame(rows).to_csv(OUT / "wms_export_C.csv", index=False)

# duplicate resubmission of vendor B to exercise dedupe
import shutil
shutil.copy(OUT / "vendorB_items.csv", OUT / "vendorB_items_RESEND.csv")

print("Generated:", [p.name for p in sorted(OUT.iterdir())])
