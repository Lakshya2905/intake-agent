"""Regression tests for the review app, run under the real Streamlit runtime.

These exist because the previous suites could not have caught a render-time
failure: severity, queue and store logic were all tested, but nothing ever
rendered a view. Streamlit's AppTest executes the actual script, so a
deprecated widget parameter, a duplicate widget id or a KeyError in a view
body fails here instead of in front of a person.

main() renders all three tabs in ONE script run, so an uncaught exception in
any single view aborts the whole page. That is why these assert on the page,
not on one tab: one fault breaks every view at once.
"""
import os
import tempfile
import unittest
from pathlib import Path

import record_store as rs

STORE_ENV = "INTAKE_RECORD_STORE"
LEDGER_ENV = "INTAKE_LEDGER_DB"
MAR = "2026-03-01T00:00:00+00:00"
JUN = "2026-06-01T00:00:00+00:00"
EFF = {"vendorD.csv": (MAR, rs.DECLARED), "vendorE.csv": (JUN, rs.DECLARED)}

APP = str(Path(__file__).parent / "review_app.py")


def seed_store(path):
    """A store exercising every branch the views can take: an approved current
    record, a proposed change against it, a conflict, a bulk act, and a human
    override whose author differs from its approver."""
    conn = rs.open_store(path)
    rs.record_batch(conn, [{"sku_id": "S1", "unit_weight_lb": 19.6,
                            "unit_length_in": 12.0, "unit_width_in": 6.0,
                            "unit_height_in": 4.0, "monthly_outbound": 400,
                            "description": "Atlas Rotor", "source_file": "vendorD.csv"}],
                   "b1", EFF)
    for row in conn.execute("SELECT id FROM observations"):
        rs.approve_change(conn, row["id"], "jordan")
    # a proposed change within tolerance, so a group card renders
    rs.record_batch(conn, [{"sku_id": "S1", "unit_weight_lb": 19.7,
                            "source_file": "vendorE.csv"}], "b2", EFF)
    # a conflict, so a conflict card renders
    rs.record_batch(conn, [{"sku_id": "S2", "unit_weight_lb": 49.6,
                            "source_file": "vendorD.csv"}], "b2", EFF)
    rs.record_batch(conn, [{"sku_id": "S2", "unit_weight_lb": 50.4,
                            "source_file": "vendorE.csv"}], "b2", EFF)
    # a human override, author distinct from approver
    oid = rs.record_observation(
        conn, "S1", rs.TIER_FIELD, "Heavy Standard", "review_app", "b2",
        effective_at=JUN, effective_at_source=rs.DECLARED,
        kind=rs.KIND_HUMAN, basis={"unit_weight_lb": 19.6},
        declared_by="alice")
    rs.approve_change(conn, oid, "bob", "customer confirmed spec")
    conn.close()


class ReviewAppRenderTest(unittest.TestCase):
    """Every assertion here is 'the page rendered without raising'."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.store = root / "records.db"
        seed_store(cls.store)
        cls._env = {STORE_ENV: os.environ.get(STORE_ENV),
                    LEDGER_ENV: os.environ.get(LEDGER_ENV)}
        os.environ[STORE_ENV] = str(cls.store)
        os.environ[LEDGER_ENV] = str(root / "ledger.db")
        # Park a real batch at the review gate on a throwaway ledger, so the
        # approvals view has a body to render rather than the empty-state
        # branch. Without this the view most likely to break is the one least
        # covered.
        from graph import run_graph
        run_graph(Path(__file__).parent / "eval" / "v2" / "incoming",
                  root / "staged", thread_id="render-test",
                  auto_approve=None, record_store_path=cls.store)

    @classmethod
    def tearDownClass(cls):
        for key, previous in cls._env.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous
        cls._tmp.cleanup()

    def app(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file(APP, default_timeout=180)
        at.run()
        return at

    def assertNoException(self, at, what):
        if at.exception:
            self.fail(f"{what} raised: {at.exception[0].value}")

    def test_the_page_renders_all_three_tabs(self):
        at = self.app()
        self.assertNoException(at, "initial render")
        self.assertEqual(len(at.tabs), 3)

    def test_no_deprecated_widget_parameters_remain(self):
        """use_container_width was removed after 2025-12-31. This asserts on
        the source rather than the render, because a version that still only
        warns would let the render pass and the app break on upgrade."""
        source = Path(APP).read_text()
        self.assertNotIn("use_container_width", source)

    def test_change_history_renders_in_every_browse_mode(self):
        for mode in ("SKU and field", "Person", "Source file"):
            at = self.app()
            radio = [r for r in at.radio if r.label == "Browse by"][0]
            radio.set_value(mode)
            at.run()
            self.assertNoException(at, f"change history [{mode}]")

    def test_approvals_queue_filters_render(self):
        for mode in ("Needs review first", "Blocked", "All"):
            at = self.app()
            queue = [r for r in at.radio if r.label == "Queue"]
            if not queue:
                self.skipTest("no batch parked at the review gate")
            queue[0].set_value(mode)
            at.run()
            self.assertNoException(at, f"approvals [{mode}]")

    def test_conflict_resolution_click_does_not_raise(self):
        at = self.app()
        for box in at.text_input:
            if box.label == "Reviewer":
                box.set_value("jordan")
        at.run()
        self.assertNoException(at, "setting reviewer")
        accept = [b for b in at.button if b.label.startswith("Accept ")]
        if not accept:
            self.skipTest("no conflict card rendered")
        accept[0].click()
        at.run()
        self.assertNoException(at, "resolving a conflict")

    def test_bulk_approve_click_does_not_raise(self):
        at = self.app()
        for box in at.text_input:
            if box.label == "Reviewer name":
                box.set_value("jordan")
        at.run()
        bulk = [b for b in at.button if b.label.startswith("Approve all")]
        if not bulk:
            self.skipTest("no group card rendered")
        bulk[0].click()
        at.run()
        self.assertNoException(at, "bulk approving a group")


if __name__ == "__main__":
    unittest.main(verbosity=2)
