"""Tests for demo mode.

The load-bearing assertion is that demo mode is OFF unless asked for. A demo
path that quietly becomes the normal path would prefill reviewer names and
seed synthetic records into a real deployment, which is exactly the sort of
thing that is discovered late.
"""
import os
import tempfile
import unittest

import demo
import demo_seed
import record_store as rs
import review_queue as rq


class DemoModeOffByDefaultTest(unittest.TestCase):
    def setUp(self):
        self._prev = os.environ.pop(demo.DEMO_ENV, None)

    def tearDown(self):
        if self._prev is not None:
            os.environ[demo.DEMO_ENV] = self._prev
        else:
            os.environ.pop(demo.DEMO_ENV, None)

    def test_demo_is_off_when_unset(self):
        self.assertFalse(demo.is_demo())

    def test_reviewer_field_is_empty_outside_the_demo(self):
        self.assertEqual(demo.default_reviewer(), "",
                         "outside the demo, approving must require typing who "
                         "you are")

    def test_banner_renders_nothing_outside_the_demo(self):
        calls = []

        class FakeSt:
            def warning(self, *a, **k):
                calls.append(a)

            def caption(self, *a, **k):
                calls.append(a)

        demo.banner(FakeSt())
        self.assertEqual(calls, [])

    def test_only_explicit_truthy_values_enable_it(self):
        for value, expected in (("1", True), ("true", True), ("TRUE", True),
                                ("yes", True), ("0", False), ("", False),
                                ("no", False), ("maybe", False)):
            os.environ[demo.DEMO_ENV] = value
            self.assertEqual(demo.is_demo(), expected, value)

    def test_runtime_version_is_reported_so_the_host_pick_is_visible(self):
        version = demo.runtime_version()
        self.assertTrue(version.startswith("Python 3."), version)

    def test_reviewer_prefills_only_when_the_demo_is_on(self):
        os.environ[demo.DEMO_ENV] = "1"
        self.assertEqual(demo.default_reviewer(), "demo-visitor")


class DemoBannerTest(unittest.TestCase):
    def setUp(self):
        os.environ[demo.DEMO_ENV] = "1"

    def tearDown(self):
        os.environ.pop(demo.DEMO_ENV, None)

    def test_banner_links_back_to_the_repository(self):
        seen = []

        class FakeSt:
            def warning(self, text, *a, **k):
                seen.append(text)

            def caption(self, *a, **k):
                pass

        demo.banner(FakeSt())
        self.assertEqual(len(seen), 1)
        text = seen[0]
        self.assertIn(demo.REPO_URL, text)
        for claim in ("synthetic", "resets", "no authentication"):
            self.assertIn(claim, text.lower(), f"banner must state: {claim}")


class DemoSeedTest(unittest.TestCase):
    """The seeded sandbox has to actually demonstrate the machinery."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = cls._tmp.name
        cls.store = os.path.join(root, "records.db")
        cls.summary = demo_seed.seed(root, cls.store,
                                     os.path.join(root, "ledger.db"))
        cls.conn = rs.open_store(cls.store)
        cls.queue = rq.flag_queue(cls.conn)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls._tmp.cleanup()

    def test_a_bulk_approvable_group_card_exists(self):
        self.assertGreaterEqual(len(self.queue["groups"]), 1)
        self.assertGreater(sum(g["bulk_count"] for g in self.queue["groups"]), 0)

    def test_an_individual_card_exists_for_an_outside_tolerance_change(self):
        reasons = [r for e in self.queue["individual"] for r in e["reasons"]]
        self.assertIn("outside_tolerance", reasons,
                      "the severity split needs a genuinely outside-tolerance "
                      "change, not only class-based individual review")

    def test_two_conflict_cards_exist_with_both_values_visible(self):
        conflicts = {c["sku_id"]: [m["value"] for m in c["members"]]
                     for c in self.queue["conflicts"]}
        self.assertEqual(sorted(conflicts), ["SKU-1008", "SKU-1011"])
        self.assertEqual(sorted(conflicts["SKU-1011"]), ["19.6", "20.4"],
                         "the pair straddling the 20 lb line must both survive")

    def test_current_records_are_populated_so_history_is_not_empty(self):
        self.assertGreater(len(rs.current_records(self.conn)), 0)

    def test_change_history_shows_author_and_approver_separately(self):
        entry = rq.attributed_history(self.conn, "SKU-1003", rs.TIER_FIELD)[0]
        self.assertIn("declared by alice", entry["origin"])
        self.assertEqual(entry["approved_by"], "bob")

    def test_a_batch_is_parked_at_the_review_gate(self):
        parked = self.conn.execute(
            "SELECT COUNT(*) c FROM observations WHERE batch_id='demo-refresh'"
        ).fetchone()["c"]
        self.assertGreater(parked, 0)

    def test_the_seed_generates_its_own_fixtures_outside_eval(self):
        """The demo must not read the frozen eval sets: an eval version bump
        would otherwise silently change what visitors see. Checked by running
        the generator, not by grepping the source, which would only prove the
        word 'eval' is absent from a comment."""
        with tempfile.TemporaryDirectory() as d:
            baseline, refresh = demo_seed.write_fixtures(d)
            for produced in (baseline, refresh):
                self.assertTrue(str(produced).startswith(d),
                                f"{produced} is outside the sandbox")
            written = sorted(p.name for p in
                             list(baseline.iterdir()) + list(refresh.iterdir()))
            self.assertEqual(written, sorted(["demo_vendor_june.csv",
                                              "demo_vendor_july.csv",
                                              "demo_wms_july.csv",
                                              "demo_wms_no_units.csv"]))
            # demo SKUs, not the frozen sets' fixtures
            text = (refresh / "demo_vendor_july.csv").read_text()
            self.assertIn("SKU-1001", text)
            for frozen in ("V2A-", "V2C-", "DDD-", "EEE-", "FFF-"):
                self.assertNotIn(frozen, text)


class DemoUnitAmbiguityTest(unittest.TestCase):
    """The honesty machinery has to be visible in the demo.

    Flagging what the system does not know is its most distinctive behaviour,
    and every other demo fixture states its units, so without this the demo
    showed everything except the part worth showing.
    """

    @classmethod
    def setUpClass(cls):
        import units
        cls.units = units
        cls._tmp = tempfile.TemporaryDirectory()
        root = cls._tmp.name
        demo_seed.seed(root, os.path.join(root, "records.db"),
                       os.path.join(root, "ledger.db"))
        import pandas as pd
        staged = pd.read_csv(os.path.join(root, "staged", "staged_review.csv"))
        cls.cards = units.ambiguity_cards(staged.to_dict(orient="records"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_one_grouped_confirmation_is_rendered(self):
        self.assertEqual(len(self.cards["groups"]), 1)
        card = self.cards["groups"][0]
        self.assertEqual(card["count"], 4)
        self.assertIn("confirm once", self.units.group_label(card))

    def test_the_grouped_readings_agree_which_is_why_they_group(self):
        tiers = set(self.cards["groups"][0]["tiers"].values())
        self.assertEqual(len(tiers), 1,
                         "these group precisely because the unit does not "
                         "change the answer")

    def test_one_straddler_is_elevated_with_both_readings_shown(self):
        self.assertEqual(len(self.cards["individual"]), 1)
        card = self.cards["individual"][0]
        self.assertEqual(card["sku_id"], "SKU-2005")
        self.assertEqual(card["tiers"],
                         {"weight lb": "Large Standard",
                          "weight kg": "Heavy Standard"})
        self.assertTrue(card["outcome_sensitive"])

    def test_the_straddler_is_not_hidden_inside_the_group(self):
        grouped = {m["sku_id"] for c in self.cards["groups"]
                   for m in c["members"]}
        self.assertNotIn("SKU-2005", grouped)

    def test_fixtures_that_state_their_units_produce_no_cards(self):
        """The other demo sources must stay clean, or the cards stop meaning
        anything."""
        sources = {c["source_file"] for c in self.cards["groups"]}
        sources |= {c["source_file"] for c in self.cards["individual"]}
        self.assertEqual(sources, {"demo_wms_no_units.csv"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
