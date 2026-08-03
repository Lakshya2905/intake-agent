"""Tests for unit provenance detection (slice 1 of the unit ambiguity spec).

The load-bearing assertion is test_v2_control_headers_are_declared. The v2
controls state their units in already-canonical form, "Net Weight (lb)" and
"Length (in)". The existing UNIT_CONVERSIONS table cannot see those, because
it is a CONVERSION table and lists only units needing conversion. Reading
"no conversion found" as "no unit stated" would mark the controls as
assumptions, and once routing lands that would push false_abstention_rate
from 0.0 to roughly 1.0 against a gating ceiling of 0.05. The gate would fail
on the controls rather than on the cases the trap was built for.
"""
import unittest

import pandas as pd

import units
from extractor import extract, score_header, unit_provenance
from schema import UNIT_ASSUMED, UNIT_DECLARED, UNIT_SENSITIVE_FIELDS


def source_of(header):
    return score_header(header)[4]


class DeclaredEvidenceTest(unittest.TestCase):
    def test_a_convertible_unit_is_declared(self):
        for header in ("Net Weight (kg)", "Length (cm)", "LENGTH_MM",
                       "UNITS PER WEEK", "YEARLY VOLUME"):
            self.assertEqual(source_of(header), UNIT_DECLARED, header)

    def test_an_already_canonical_unit_is_also_declared(self):
        """The case UNIT_CONVERSIONS cannot see."""
        for header in ("Net Weight (lb)", "Length (in)", "Width (in)",
                       "Height (in)", "Monthly Demand"):
            self.assertEqual(source_of(header), UNIT_DECLARED, header)

    def test_v2_control_headers_are_declared(self):
        """Guards the gating ceiling: these must never route to abstention."""
        controls = ["Item Code", "Material Description", "Net Weight (lb)",
                    "Length (in)", "Width (in)", "Height (in)",
                    "Monthly Demand"]
        assumed = [h for h in controls if source_of(h) == UNIT_ASSUMED]
        self.assertEqual(assumed, [],
                         "a control header read as an assumption would flag "
                         "the controls and break false_abstention_rate")


class AssumedEvidenceTest(unittest.TestCase):
    def test_a_bare_measurement_header_is_assumed(self):
        for header in ("WGT", "UNIT WT", "L", "W", "H"):
            self.assertEqual(source_of(header), UNIT_ASSUMED, header)

    def test_the_v2_family_b_header_is_the_one_the_trap_targets(self):
        self.assertEqual(source_of("WGT"), UNIT_ASSUMED)

    def test_counts_are_not_unit_sensitive(self):
        """12 per case is 12 per case in any system, so a count is never an
        assumption about units."""
        for header in ("Pcs per Carton", "CASE QTY", "Cases per Pallet"):
            self.assertIsNone(source_of(header), header)

    def test_non_measurement_fields_have_no_unit_provenance(self):
        for header in ("Item Code", "Material Description", "TEMP ZONE",
                       "HAZ FLAG"):
            self.assertIsNone(source_of(header), header)

    def test_provenance_is_only_computed_for_unit_sensitive_fields(self):
        self.assertIsNone(unit_provenance("sku_id", None, "sku", "SKU"))
        for field in UNIT_SENSITIVE_FIELDS:
            self.assertEqual(unit_provenance(field, None, "zzz", "zzz"),
                             UNIT_ASSUMED, field)


class ReportTest(unittest.TestCase):
    def test_extract_reports_unit_provenance_per_field(self):
        df = pd.DataFrame([{"Item Code": "S1", "Net Weight (lb)": 10.0,
                            "L": 12.0, "Monthly Demand": 100}])
        _, report = extract(df, "mixed.csv")
        got = report["field_unit_source"]
        self.assertEqual(got["unit_weight_lb"], UNIT_DECLARED)
        self.assertEqual(got["unit_length_in"], UNIT_ASSUMED)
        self.assertEqual(got["monthly_outbound"], UNIT_DECLARED)
        self.assertNotIn("sku_id", got, "sku_id has no unit to state")

    def test_a_file_can_be_mixed(self):
        """One stated column does not vouch for an unstated one."""
        df = pd.DataFrame([{"MATERIAL": "S1", "WGT": 10.0,
                            "LENGTH_MM": 300, "WIDTH_MM": 150,
                            "HEIGHT_MM": 100, "UNITS PER WEEK": 20}])
        _, report = extract(df, "wms.csv")
        got = report["field_unit_source"]
        self.assertEqual(got["unit_weight_lb"], UNIT_ASSUMED)
        self.assertEqual(got["unit_length_in"], UNIT_DECLARED)


class FrozenSetSurfaceTest(unittest.TestCase):
    """What the frozen sets actually contain, so the blast radius of later
    slices is a measured number rather than an expectation."""

    def unit_sources(self, path):
        df = pd.read_excel(path) if str(path).endswith("xlsx") else pd.read_csv(path)
        return extract(df, str(path))[1]["field_unit_source"]

    def test_v1_wms_and_vendor_e_weights_are_assumed(self):
        wms = self.unit_sources("eval/incoming/eval_wmsF.csv")
        vendor_e = self.unit_sources("eval/incoming/eval_vendorE.csv")
        self.assertEqual(wms["unit_weight_lb"], UNIT_ASSUMED)
        self.assertEqual(vendor_e["unit_weight_lb"], UNIT_ASSUMED)
        # vendorE states no units for its dimensions either
        self.assertEqual(vendor_e["unit_length_in"], UNIT_ASSUMED)

    def test_v1_vendor_d_states_its_units(self):
        vendor_d = self.unit_sources("eval/incoming/eval_vendorD.xlsx")
        self.assertEqual(vendor_d["unit_weight_lb"], UNIT_DECLARED)
        self.assertEqual(vendor_d["unit_length_in"], UNIT_DECLARED)

    def test_v2_controls_and_family_b_split_as_the_trap_intends(self):
        controls = self.unit_sources("eval/v2/incoming/v2_wmsG.csv")
        family_b = self.unit_sources("eval/v2/incoming/v2_wmsJ.csv")
        self.assertEqual(controls["unit_weight_lb"], UNIT_DECLARED)
        self.assertEqual(family_b["unit_weight_lb"], UNIT_ASSUMED)
        self.assertEqual(family_b["unit_length_in"], UNIT_DECLARED,
                         "only the weight is ambiguous in family (b)")


class ConfigTest(unittest.TestCase):
    def test_config_loads_with_a_version(self):
        self.assertEqual(units.config_version(), 1)

    def test_every_provenance_has_a_cap_entry(self):
        caps = units.load_config()["confidence_caps"]
        for provenance in ("declared", "assumed", "inferred_internal",
                           "inferred_plausibility",
                           "inferred_source_convention"):
            self.assertIn(provenance, caps)

    def test_assumed_is_capped_and_declared_is_not(self):
        self.assertEqual(units.confidence_cap(UNIT_ASSUMED), 0.50)
        self.assertIsNone(units.confidence_cap(UNIT_DECLARED))

    def test_an_unknown_provenance_caps_at_the_strictest_value(self):
        """A provenance nobody has classified is not evidence of knowledge."""
        self.assertEqual(units.confidence_cap("something_new"), 0.50)

    def test_candidate_readings_exist_for_every_unit_sensitive_field(self):
        for field in UNIT_SENSITIVE_FIELDS:
            self.assertGreaterEqual(len(units.candidate_units(field)), 2, field)

    def test_the_canonical_reading_is_first_and_is_identity(self):
        for field in ("unit_weight_lb", "unit_length_in"):
            multipliers = list(units.candidate_units(field).values())
            self.assertEqual(multipliers[0], 1.0, field)


if __name__ == "__main__":
    unittest.main(verbosity=2)
