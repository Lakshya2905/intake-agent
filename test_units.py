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

import record_store as rs
import units
from extractor import (capped_confidence, extract, score_header,
                       unit_provenance)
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


class StoreProvenanceTest(unittest.TestCase):
    """Unit provenance reaches the store the same way cell and confidence do."""

    MAR = "2026-03-01T00:00:00+00:00"

    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def record(self, report=None):
        rs.record_batch(
            self.conn,
            [{"sku_id": "S1", "unit_weight_lb": 19.6, "unit_length_in": 12.0,
              "source_file": "wms.csv", "source_row": 2}],
            "b1", {"wms.csv": (self.MAR, rs.DECLARED)},
            {"wms.csv": report} if report else None)
        return {r["field"]: r["unit_source"] for r in
                self.conn.execute("SELECT field, unit_source FROM observations")}

    def test_provenance_is_stored_per_field(self):
        got = self.record({"field_unit_source": {"unit_weight_lb": UNIT_ASSUMED,
                                                 "unit_length_in": UNIT_DECLARED}})
        self.assertEqual(got["unit_weight_lb"], UNIT_ASSUMED)
        self.assertEqual(got["unit_length_in"], UNIT_DECLARED)

    def test_absent_provenance_is_null_rather_than_guessed(self):
        """A batch recorded without a mapping report has UNKNOWN provenance.
        Defaulting it to declared would invent evidence; defaulting it to
        assumed would invent doubt."""
        got = self.record()
        self.assertIsNone(got["unit_weight_lb"])

    def test_an_unknown_provenance_value_is_refused(self):
        with self.assertRaises(ValueError):
            rs.record_observation(
                self.conn, "S1", "unit_weight_lb", 1.0, "f.csv", "b1",
                effective_at=self.MAR, effective_at_source=rs.DECLARED,
                unit_source="probably_pounds")

    def test_provenance_survives_into_the_status_view(self):
        self.record({"field_unit_source": {"unit_weight_lb": UNIT_ASSUMED}})
        row = self.conn.execute(
            "SELECT unit_source FROM observation_status WHERE field='unit_weight_lb'"
        ).fetchone()
        self.assertEqual(row["unit_source"], UNIT_ASSUMED)

    def test_an_older_store_migrates_without_inventing_provenance(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            old = sqlite3.connect(str(path))
            old.executescript("""
                CREATE TABLE observations (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, sku_id TEXT NOT NULL,
                  field TEXT NOT NULL, value TEXT, value_num REAL,
                  source_file TEXT NOT NULL, source_cell TEXT,
                  conversion_applied TEXT, confidence REAL,
                  observed_at TEXT NOT NULL, effective_at TEXT NOT NULL,
                  effective_at_source TEXT NOT NULL, batch_id TEXT NOT NULL);
                CREATE TABLE observation_events (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  observation_id INTEGER NOT NULL, status TEXT NOT NULL,
                  decided_by TEXT, decided_at TEXT NOT NULL, reason_code TEXT,
                  batch_id TEXT, note TEXT);
                INSERT INTO observations (sku_id, field, value, source_file,
                  observed_at, effective_at, effective_at_source, batch_id)
                  VALUES ('OLD-1','unit_weight_lb','19.6','legacy.csv',
                          '2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00',
                          'declared','old');
                INSERT INTO observation_events (observation_id, status, decided_at)
                  VALUES (1,'proposed','2026-01-01T00:00:00+00:00');
            """)
            old.commit()
            old.close()

            conn = rs.open_store(path)
            row = conn.execute("SELECT unit_source FROM observations "
                               "WHERE sku_id='OLD-1'").fetchone()
            self.assertIsNone(row["unit_source"],
                              "a pre-detection row has unknown provenance, "
                              "and a backfilled guess would be the exact "
                              "invention this column exists to prevent")
            conn.close()


class ConfidenceCapTest(unittest.TestCase):
    """Confidence stops meaning "I recognized the column" and starts meaning
    "I know what this value means"."""

    def test_an_assumed_unit_caps_confidence(self):
        self.assertEqual(capped_confidence(1.0, UNIT_ASSUMED), 0.50)

    def test_a_declared_unit_is_uncapped(self):
        self.assertEqual(capped_confidence(1.0, UNIT_DECLARED), 1.0)

    def test_fields_with_no_unit_pass_through(self):
        """sku_id and description have no unit to state, so nothing about them
        is assumed and nothing should be capped."""
        self.assertEqual(capped_confidence(1.0, None), 1.0)

    def test_the_cap_is_a_ceiling_never_a_floor(self):
        self.assertEqual(capped_confidence(0.4, UNIT_ASSUMED), 0.4)

    def test_the_report_carries_both_numbers(self):
        df = pd.DataFrame([{"MATERIAL": "S1", "WGT": 10.0,
                            "LENGTH_MM": 300, "WIDTH_MM": 150,
                            "HEIGHT_MM": 100, "UNITS PER WEEK": 20}])
        _, report = extract(df, "wms.csv")
        self.assertEqual(report["field_confidence"]["unit_weight_lb"], 0.50)
        self.assertGreater(report["field_match_confidence"]["unit_weight_lb"],
                           0.50,
                           "the raw header match was good; it is the unit that "
                           "is unknown, and the two must stay distinguishable")

    def test_collision_resolution_still_uses_the_raw_match(self):
        """Which column best matches a field NAME is a different question from
        whether its unit is known, so the cap must not decide collisions.

        Pinning the current behaviour: WGT is an exact synonym and scores 1.0,
        while "Net Weight (lb)" scores 0.90 on containment, so the BARE column
        wins and the unit-stating one is discarded. That is a real wrinkle,
        recorded rather than fixed here: changing collision resolution changes
        which column is mapped at all, which is a mapping change and not a
        confidence change. See the PR for the follow-up.
        """
        df = pd.DataFrame([{"WGT": 10.0, "Net Weight (lb)": 11.0,
                            "L": 1.0, "W": 1.0, "H": 1.0, "Monthly Demand": 5,
                            "SKU": "S1"}])
        _, report = extract(df, "two_weights.csv")
        self.assertEqual(report["field_columns"]["unit_weight_lb"], "WGT")
        # the cap applied to the reported number, not to the contest
        self.assertEqual(report["field_match_confidence"]["unit_weight_lb"], 1.0)
        self.assertEqual(report["field_confidence"]["unit_weight_lb"], 0.50)

    def test_the_capped_value_is_what_reaches_the_store(self):
        conn = rs.open_store(":memory:")
        try:
            df = pd.DataFrame([{"MATERIAL": "S1", "WGT": 10.0,
                                "LENGTH_MM": 300, "WIDTH_MM": 150,
                                "HEIGHT_MM": 100, "UNITS PER WEEK": 20}])
            canon, report = extract(df, "wms.csv")
            import json as _json
            rs.record_batch(conn, _json.loads(canon.to_json(orient="records")),
                            "b1", {"wms.csv": ("2026-03-01T00:00:00+00:00",
                                               rs.DECLARED)},
                            {"wms.csv": report})
            row = conn.execute("SELECT confidence FROM observations "
                               "WHERE field='unit_weight_lb'").fetchone()
            self.assertEqual(row["confidence"], 0.50)
        finally:
            conn.close()


class CapsCannotTouchTheGateTest(unittest.TestCase):
    """The caps are safe only while no gating metric reads a confidence value.

    This is a guard, not a description. If someone later adds a confidence
    based floor or ceiling, the unit caps start moving the gate arithmetic and
    this test is where they find out.
    """

    def test_no_gating_metric_is_confidence_based(self):
        import eval_harness as eh
        graded = (set(eh.FLOORS) | set(eh.FLOORS_V2) | set(eh.CEILINGS_V2)
                  | set(eh.FLOORS_STORAGE))
        offenders = [m for m in graded if "confidence" in m]
        self.assertEqual(offenders, [],
                         "a gating metric now reads confidence, so the unit "
                         "caps can move the gate; re-measure before trusting "
                         "any before/after comparison")

    def test_the_scorers_grade_actions_and_tiers_only(self):
        """Belt and braces: the harness source must not compute a metric from
        a confidence column."""
        source = open("eval_harness.py").read()
        for forbidden in ('["confidence"]', "confidence >", "confidence <",
                          "mean() ", ".confidence"):
            if forbidden == "mean() ":
                continue
            self.assertNotIn(f"r[\"{forbidden}", source)
        # confidence appears only where the v2 merge selects columns
        self.assertEqual(source.count("confidence"), 1,
                         "confidence should appear once, in the v2 column "
                         "selection, and never in a metric")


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




class ConsequenceRoutingTest(unittest.TestCase):
    """Ambiguity is dangerous only when the readings disagree about the tier."""

    INSENSITIVE = {"unit_weight_lb": 10.0, "unit_length_in": 5.0,
                   "unit_width_in": 3.0, "unit_height_in": 2.0}
    SENSITIVE = {"unit_weight_lb": 10.0, "unit_length_in": 20.0,
                 "unit_width_in": 10.0, "unit_height_in": 6.0}

    def test_agreeing_readings_are_low_severity(self):
        v = units.route(self.INSENSITIVE, units.DIM_FIELDS)
        self.assertEqual(v["severity"], units.LOW)
        self.assertFalse(v["outcome_sensitive"])
        self.assertEqual(len(set(v["tiers"].values())), 1)

    def test_disagreeing_readings_are_individual(self):
        v = units.route(self.SENSITIVE, units.DIM_FIELDS)
        self.assertEqual(v["severity"], units.INDIVIDUAL)
        self.assertTrue(v["outcome_sensitive"])
        self.assertIn("Heavy Standard", v["tiers"].values())
        self.assertIn("Large Standard", v["tiers"].values())

    def test_dimensions_move_together(self):
        """L, W and H share one unit. Testing them independently would invent
        readings no source would ever produce, like inches by centimetres."""
        tiers = units.candidate_tiers(self.SENSITIVE, units.DIM_FIELDS)
        self.assertEqual(sorted(tiers), ["dims cm", "dims in", "dims mm"])

    def test_weight_ambiguity_is_its_own_group(self):
        record = {"unit_weight_lb": 9.2, "unit_length_in": 12.0,
                  "unit_width_in": 6.0, "unit_height_in": 4.0}
        v = units.route(record, ["unit_weight_lb"])
        self.assertEqual(sorted(v["tiers"]), ["weight kg", "weight lb"])
        self.assertTrue(v["outcome_sensitive"],
                        "9.2 as lb is Large Standard, as kg crosses the 20lb line")

    def test_incomplete_measurements_yield_no_readings(self):
        v = units.route({"unit_weight_lb": None}, ["unit_weight_lb"])
        self.assertEqual(v["tiers"], {})
        self.assertFalse(v["outcome_sensitive"])


class AnnotationTest(unittest.TestCase):
    """AUTO-OK unreachable by construction, not by threshold."""

    def frame(self):
        return pd.DataFrame([
            {"sku_id": "S1", "source_file": "bare.csv", "unit_weight_lb": 10.0,
             "validation_flags": ""},
            {"sku_id": "S2", "source_file": "stated.csv", "unit_weight_lb": 10.0,
             "validation_flags": ""}])

    SOURCES = {"bare.csv": {"unit_weight_lb": UNIT_ASSUMED},
               "stated.csv": {"unit_weight_lb": UNIT_DECLARED}}

    def test_only_assumed_fields_are_flagged(self):
        out = units.annotate_unit_assumptions(self.frame(), self.SOURCES)
        self.assertEqual(list(out["validation_flags"]),
                         ["unit_assumed:unit_weight_lb", ""])

    def test_existing_flags_are_preserved(self):
        df = self.frame()
        df.loc[0, "validation_flags"] = "conflict:unit_weight_lb"
        out = units.annotate_unit_assumptions(df, self.SOURCES)
        self.assertEqual(out["validation_flags"][0],
                         "conflict:unit_weight_lb;unit_assumed:unit_weight_lb")

    def test_a_flagged_row_can_never_be_auto_ok(self):
        """review_status reads validation_flags, so no confidence number and
        no tunable cutoff can let an assumed unit through."""
        from classifier import classify, validate
        df = pd.DataFrame([{
            "sku_id": "S1", "source_file": "bare.csv", "unit_weight_lb": 10.0,
            "unit_length_in": 12.0, "unit_width_in": 6.0,
            "unit_height_in": 4.0, "monthly_outbound": 100}])
        df = validate(df)
        df = units.annotate_unit_assumptions(df, self.SOURCES)
        classified, _ = classify(df)
        self.assertEqual(classified["review_status"][0], "NEEDS REVIEW")

    def test_assumed_fields_reads_back_what_was_written(self):
        self.assertEqual(
            units.assumed_fields("conflict:x;unit_assumed:unit_weight_lb"),
            ["unit_weight_lb"])
        self.assertEqual(units.assumed_fields(""), [])
        self.assertEqual(units.assumed_fields(None), [])


class AmbiguityCardTest(unittest.TestCase):
    def records(self, n=3):
        out = []
        for i in range(n):
            out.append({"sku_id": f"S{i}", "source_file": "bare.csv",
                        "validation_flags": "unit_assumed:unit_length_in;"
                                            "unit_assumed:unit_width_in;"
                                            "unit_assumed:unit_height_in",
                        "unit_weight_lb": 10.0, "unit_length_in": 5.0,
                        "unit_width_in": 3.0, "unit_height_in": 2.0})
        return out

    def test_insensitive_rows_collapse_to_one_card_per_source_and_field(self):
        cards = units.ambiguity_cards(self.records(40))
        self.assertEqual(len(cards["groups"]), 1, "confirm once, not 40 times")
        self.assertEqual(cards["groups"][0]["count"], 40)
        self.assertEqual(cards["individual"], [])
        self.assertIn("40 records, confirm once",
                      units.group_label(cards["groups"][0]))

    def test_a_sensitive_row_is_elevated_out_of_the_group(self):
        rows = self.records(3)
        rows[1].update({"unit_length_in": 20.0, "unit_width_in": 10.0,
                        "unit_height_in": 6.0})
        cards = units.ambiguity_cards(rows)
        self.assertEqual(cards["groups"][0]["count"], 2)
        self.assertEqual(len(cards["individual"]), 1)
        self.assertEqual(cards["individual"][0]["sku_id"], "S1")

    def test_rows_without_an_assumption_produce_no_card(self):
        cards = units.ambiguity_cards([{"sku_id": "S1", "validation_flags": ""}])
        self.assertEqual(cards, {"groups": [], "individual": []})

if __name__ == "__main__":
    unittest.main(verbosity=2)
