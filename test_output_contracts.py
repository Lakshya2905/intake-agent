"""Tests for output contracts (slice 4 of docs/record_store_spec.md).

The load-bearing ones are:
  test_a_dry_run_render_cannot_be_submitted   the structural guarantee
  test_required_field_with_no_value_blocks    the broken fixture earning its keep
"""
import unittest

import output_contracts as oc
import record_store as rs

MAR = "2026-03-01T00:00:00+00:00"
EFF = {"vendorD.csv": (MAR, rs.DECLARED)}

FULL = {"sku_id": "S1", "description": "Atlas Rotor 7", "unit_weight_lb": 19.6,
        "unit_length_in": 12.0, "unit_width_in": 6.0, "unit_height_in": 4.0,
        "monthly_outbound": 420, "units_per_case": 12,
        "temp_requirement": "ambient", "hazmat_flag": "N",
        "source_file": "vendorD.csv"}


class ContractLoadingTest(unittest.TestCase):
    def test_the_real_contract_loads(self):
        contract = oc.load_contract("demand_agent")
        self.assertEqual(contract["target"], "demand_agent")
        self.assertEqual(contract["contract_schema_version"], 1)

    def test_only_sku_and_throughput_are_required(self):
        contract = oc.load_contract("demand_agent")
        required = [f["source_field"] for f in contract["fields"]
                    if f.get("required")]
        self.assertEqual(sorted(required), ["monthly_outbound", "sku_id"])

    def test_fixtures_are_not_deployable_targets(self):
        targets = oc.list_targets()
        self.assertIn("demand_agent", targets)
        self.assertNotIn("broken_missing_required", targets)

    def test_the_broken_fixture_still_loads_when_asked_for_by_path(self):
        contract = oc.load_contract(
            oc.FIXTURE_DIR / "broken_missing_required.yaml")
        self.assertEqual(contract["target"], "broken_missing_required")

    def test_a_format_outside_the_settled_scope_is_refused(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.yaml"
            path.write_text(
                "target: bad\ncontract_schema_version: 1\nfields:\n"
                "  - target_field: X\n    source_field: sku_id\n"
                "    required: true\n    format: {type: template}\n")
            with self.assertRaises(ValueError) as ctx:
                oc.load_contract(path)
            self.assertIn("contract_schema_version", str(ctx.exception))


class FormattingTest(unittest.TestCase):
    def test_numeric_precision(self):
        self.assertEqual(oc.render_value(19.567, {"type": "number",
                                                  "precision": 2}), "19.57")
        self.assertEqual(oc.render_value(420, {"type": "number",
                                               "precision": 0}), "420")

    def test_unit_label_is_a_label_not_a_conversion(self):
        out = oc.render_value(19.6, {"type": "number", "precision": 2,
                                     "unit_label": "lb"})
        self.assertEqual(out, "19.60 lb")

    def test_date_rendering(self):
        self.assertEqual(oc.render_value(MAR, {"type": "date",
                                               "pattern": "%Y-%m-%d"}),
                         "2026-03-01")

    def test_absent_values_render_empty_and_are_never_defaulted(self):
        for absent in (None, "", "   "):
            self.assertEqual(oc.render_value(absent, {"type": "number",
                                                      "precision": 2}), oc.EMPTY)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")
        self.contract = oc.load_contract("demand_agent")

    def tearDown(self):
        self.conn.close()

    def seed(self, record=None, approve=True):
        rs.record_batch(self.conn, [record or FULL], "b1", EFF)
        if approve:
            for row in self.conn.execute("SELECT id FROM observations"):
                rs.approve_change(self.conn, row["id"], "jordan")

    def test_approved_record_renders_every_contract_column(self):
        self.seed()
        result = oc.render_for_submit(self.conn, self.contract)
        self.assertEqual(len(result.rows), 1)
        row = result.rows[0]
        self.assertEqual([f["target_field"] for f in self.contract["fields"]],
                         list(row))
        self.assertEqual(row["sku_id"], "S1")
        self.assertEqual(row["monthly_outbound"], "420")
        self.assertEqual(row["effective_at"], "2026-03-01")

    def test_unmapped_optional_field_emits_the_column_empty(self):
        """velocity_band and handling_group are computed after the merge node,
        so the store does not carry them. The agent still gets the columns."""
        self.seed()
        row = oc.render_for_submit(self.conn, self.contract).rows[0]
        for absent in ("velocity_band", "handling_group"):
            self.assertIn(absent, row, "the column must still exist")
            self.assertEqual(row[absent], oc.EMPTY)

    def test_uncertainty_travels_with_the_value(self):
        rs.record_batch(
            self.conn, [FULL], "b1", EFF,
            {"vendorD.csv": {"field_columns": {"monthly_outbound": "VOL",
                                               "description": "DESC"},
                             "field_confidence": {"monthly_outbound": 0.91,
                                                  "description": 0.62}}})
        for row in self.conn.execute("SELECT id FROM observations"):
            rs.approve_change(self.conn, row["id"], "jordan")
        row = oc.render_for_submit(self.conn, self.contract).rows[0]
        self.assertEqual(row["min_confidence"], "0.62",
                         "the weakest mapped field sets the record's ceiling")
        self.assertEqual(row["effective_at_basis"], rs.DECLARED)

    def test_required_field_with_no_value_blocks(self):
        """The broken fixture earning its keep: unit_cost has no source."""
        self.seed()
        broken = oc.load_contract(oc.FIXTURE_DIR / "broken_missing_required.yaml")
        result = oc.render_for_submit(self.conn, broken)
        self.assertEqual(result.rows, [], "nothing may render")
        self.assertEqual(len(result.blocked), 1)
        blocked = result.blocked[0]
        self.assertEqual(blocked["review_status"], oc.BLOCKED)
        self.assertEqual(blocked["reason"], oc.NEEDS_FOLLOW_UP)
        self.assertEqual(blocked["missing_required"], ["Unit Cost"])

    def test_blocking_never_invents_a_value(self):
        self.seed()
        broken = oc.load_contract(oc.FIXTURE_DIR / "broken_missing_required.yaml")
        blocked = oc.render_for_submit(self.conn, broken).blocked[0]
        self.assertEqual(blocked["row"]["Unit Cost"], oc.EMPTY,
                         "no zero, no placeholder, no guess")

    def test_unapproved_records_do_not_render_for_submit(self):
        self.seed(approve=False)
        result = oc.render_for_submit(self.conn, self.contract)
        self.assertEqual(result.rows, [])
        self.assertEqual(result.blocked, [])


class DryRunTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")
        self.contract = oc.load_contract("demand_agent")
        rs.record_batch(self.conn, [FULL], "b1", EFF)   # nothing approved

    def tearDown(self):
        self.conn.close()

    def test_preview_renders_proposed_values(self):
        result = oc.render_preview(self.conn, self.contract)
        self.assertEqual(result.mode, "DRY RUN")
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.rows[0]["monthly_outbound"], "420")

    def test_submit_render_of_the_same_data_is_empty(self):
        self.assertEqual(oc.render_for_submit(self.conn, self.contract).rows, [],
                         "nothing is approved, so nothing is submittable")

    def test_a_dry_run_render_cannot_be_submitted(self):
        """The structural guarantee: attempting it raises on type, not on a
        flag someone could set."""
        preview = oc.render_preview(self.conn, self.contract)
        with self.assertRaises(TypeError) as ctx:
            oc.submission_payload(preview, self.conn, self.contract)
        self.assertIn("DryRunRender", str(ctx.exception))

    def test_there_is_no_conversion_from_dry_run_to_approved(self):
        preview = oc.render_preview(self.conn, self.contract)
        self.assertNotIsInstance(preview, oc.ApprovedRender)
        # and no attribute flip can make it one
        preview.mode = "APPROVED"
        with self.assertRaises(TypeError):
            oc.submission_payload(preview, self.conn, self.contract)


class SubmitGuardTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")
        self.contract = oc.load_contract("demand_agent")

    def tearDown(self):
        self.conn.close()

    def test_approved_rows_pass_the_trace_check(self):
        rs.record_batch(self.conn, [FULL], "b1", EFF)
        for row in self.conn.execute("SELECT id FROM observations"):
            rs.approve_change(self.conn, row["id"], "jordan")
        render = oc.render_for_submit(self.conn, self.contract)
        payload = oc.submission_payload(render, self.conn, self.contract)
        self.assertEqual(len(payload), 1)

    def test_a_row_that_does_not_trace_to_an_approved_record_is_refused(self):
        """Second guard: even a genuine ApprovedRender is re-verified, so a
        hand-assembled or stale one cannot smuggle a value through."""
        forged = oc.ApprovedRender("demand_agent", 1,
                                   [{"sku_id": "GHOST-1"}], [])
        with self.assertRaises(ValueError) as ctx:
            oc.submission_payload(forged, self.conn, self.contract)
        self.assertIn("do not trace to an approved current record",
                      str(ctx.exception))

    def test_a_contract_without_sku_cannot_be_traced_and_is_refused(self):
        contract = {"target": "no_key", "fields": [
            {"target_field": "W", "source_field": "unit_weight_lb",
             "required": True, "format": {"type": "number"}}]}
        render = oc.ApprovedRender("no_key", 1, [{"W": "1.00"}], [])
        with self.assertRaises(ValueError) as ctx:
            oc.submission_payload(render, self.conn, contract)
        self.assertIn("no sku_id field", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
