"""Canonical schema. Every source file maps into these fields.
Canonical units: weight in lb, dimensions in inches, volume in units/month.
"""

CANONICAL_FIELDS = {
    # field_name: (required_for_classification, description)
    "sku_id":            (True,  "Unique SKU identifier"),
    "description":       (False, "Item description"),
    "unit_weight_lb":    (True,  "Weight of one sellable unit, lb"),
    "unit_length_in":    (True,  "Longest side of one unit, in"),
    "unit_width_in":     (True,  "Second dimension, in"),
    "unit_height_in":    (True,  "Third dimension, in"),
    "units_per_case":    (False, "Sellable units per case"),
    "case_weight_lb":    (False, "Case weight, lb"),
    "cases_per_pallet":  (False, "Cases per pallet"),
    "monthly_outbound":  (True,  "Monthly outbound volume, units"),
    "storage_sqft":      (False, "Storage footprint, sq ft"),
    "temp_requirement":  (False, "ambient / chilled / frozen"),
    "hazmat_flag":       (False, "Y/N hazardous material"),
}

REQUIRED = [f for f, (req, _) in CANONICAL_FIELDS.items() if req]

# Known header variants per canonical field. Deliberately generic across
# common WMS/ERP export conventions. Matching is fuzzy on top of this list,
# so it doesn't need to be exhaustive; it needs to anchor the fuzzy match.
HEADER_SYNONYMS = {
    "sku_id": ["sku", "sku id", "sku_code", "item", "item number", "item no",
               "item code", "part number", "part no", "material", "material number",
               "product id", "product code", "article", "article number", "itm_nbr"],
    "description": ["description", "item description", "product name", "desc",
                    "item name", "material description", "prod_desc"],
    "unit_weight_lb": ["weight", "unit weight", "item weight", "weight lb", "weight lbs",
                       "wt", "unit wt", "net weight", "each weight", "weight kg",
                       "unit_weight_kg", "gross weight", "wgt"],
    "unit_length_in": ["length", "unit length", "len", "length in", "length cm",
                       "l", "depth", "longest side", "dim l", "length_mm"],
    "unit_width_in": ["width", "unit width", "wid", "width in", "width cm", "w",
                      "dim w", "width_mm"],
    "unit_height_in": ["height", "unit height", "hgt", "height in", "height cm",
                       "h", "dim h", "height_mm"],
    "units_per_case": ["units per case", "case pack", "case qty", "pack size",
                       "units/case", "each per case", "inner pack", "case_pack_qty",
                       "pcs per carton"],
    "case_weight_lb": ["case weight", "carton weight", "case wt", "master carton weight",
                       "case weight kg"],
    "cases_per_pallet": ["cases per pallet", "ti hi", "tihi", "pallet qty",
                         "cases/pallet", "case per plt", "plt qty"],
    "monthly_outbound": ["monthly volume", "outbound units", "monthly outbound",
                         "units per month", "monthly sales", "avg monthly units",
                         "shipped units", "monthly demand", "units shipped",
                         "annual volume", "annual units", "yearly volume",
                         "weekly volume", "units per week", "out_qty_month"],
    "storage_sqft": ["storage sqft", "footprint", "sq ft", "storage area",
                     "floor space", "sqft", "storage_sqm", "area sqm"],
    "temp_requirement": ["temp", "temperature", "temp zone", "storage temp",
                         "temp requirement", "climate", "storage condition"],
    "hazmat_flag": ["hazmat", "hazardous", "haz flag", "dangerous goods", "dg flag",
                    "hazmat y/n", "un class"],
}

# Fields whose meaning changes with the unit. A count is dimensionless: 12 per
# case is 12 per case in any system, so units_per_case and cases_per_pallet are
# not unit-sensitive and are never marked assumed.
UNIT_SENSITIVE_FIELDS = ("unit_weight_lb", "case_weight_lb", "unit_length_in",
                         "unit_width_in", "unit_height_in", "storage_sqft",
                         "monthly_outbound")

# Units ALREADY in canonical form. A header saying "(lb)" or "(in)" states its
# unit plainly; it simply needs no conversion.
#
# UNIT_CONVERSIONS cannot serve this purpose. It is a conversion table, so it
# lists only units that need converting and omits lb and in entirely. Treating
# "no conversion found" as "no unit stated" would mark every explicitly
# canonical header as an assumption, which is the opposite of the truth.
CANONICAL_UNIT_EVIDENCE = {
    "unit_weight_lb": ["lb", "lbs", "pound", "pounds"],
    "case_weight_lb": ["lb", "lbs", "pound", "pounds"],
    "unit_length_in": ["in", "inch", "inches"],
    "unit_width_in": ["in", "inch", "inches"],
    "unit_height_in": ["in", "inch", "inches"],
    "storage_sqft": ["sqft", "sq ft", "square feet", "ft2"],
    "monthly_outbound": ["monthly", "month", "months", "mo", "per month"],
}

# Unit provenance for a mapped column.
UNIT_DECLARED = "declared"      # the header states its unit, converted or not
UNIT_ASSUMED = "assumed"        # no evidence anywhere; canonical was assumed
# Inference upgrades an assumption when evidence supports one reading. Not yet
# produced by anything: detection lands first, inference is a later slice.
UNIT_INFERRED_CONVENTION = "inferred_source_convention"
UNIT_INFERRED_INTERNAL = "inferred_internal"
UNIT_INFERRED_PLAUSIBILITY = "inferred_plausibility"

UNIT_SOURCES = (UNIT_DECLARED, UNIT_ASSUMED, UNIT_INFERRED_CONVENTION,
                UNIT_INFERRED_INTERNAL, UNIT_INFERRED_PLAUSIBILITY)

# Unit hints found in header text -> (canonical_note, multiplier to canonical unit)
UNIT_CONVERSIONS = {
    "kg":  ("kg to lb",   2.20462),
    "g":   ("g to lb",    0.00220462),
    "cm":  ("cm to in",   0.393701),
    "mm":  ("mm to in",   0.0393701),
    "sqm": ("sqm to sqft", 10.7639),
    "annual": ("annual to monthly", 1.0 / 12.0),
    "yearly": ("annual to monthly", 1.0 / 12.0),
    "week": ("weekly to monthly", 4.345),
}
