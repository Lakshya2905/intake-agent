"""Tests for severity classification, the review queue, approval acts and the
derived override log. stdlib unittest; runs inside the eval harness.

The load-bearing one is test_clean_refresh_is_one_card_and_one_act: an 800
field clean refresh has to arrive as a single group card and be approvable as
a single logged act, or the dashboard is unusable at real volume.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

import record_store as rs
import review_queue as rq
import severity

MAR = "2026-03-01T00:00:00+00:00"
JUN = "2026-06-01T00:00:00+00:00"
EFF = {"jan.csv": (MAR, rs.DECLARED), "jul.csv": (JUN, rs.DECLARED)}


class SeverityTest(unittest.TestCase):
    def setUp(self):
        self.cfg = severity.load_config()

    def test_physical_within_tolerance_is_bulk_approvable(self):
        v = severity.classify_change("unit_weight_lb", 100.0, 101.0, self.cfg)
        self.assertEqual(v["severity"], severity.LOW)
        self.assertTrue(v["bulk_approvable"])

    def test_physical_outside_tolerance_is_individual(self):
        v = severity.classify_change("unit_weight_lb", 100.0, 120.0, self.cfg)
        self.assertEqual(v["severity"], severity.INDIVIDUAL)
        self.assertIn("outside_tolerance", v["reasons"])

    def test_absolute_bound_protects_small_values(self):
        # 0.05 lb on a 1 lb item is 5 percent, over the relative bound, but
        # inside the 0.1 lb absolute bound. Larger of the two wins.
        self.assertTrue(severity.within_tolerance("unit_weight_lb", 1.0, 1.05,
                                                  self.cfg))

    def test_tier_flip_forces_individual_even_inside_tolerance(self):
        v = severity.classify_change("unit_weight_lb", 19.9, 20.05, self.cfg,
                                     tier_changed=True)
        self.assertEqual(v["severity"], severity.INDIVIDUAL)
        self.assertIn("tier_flip", v["reasons"])

    def test_unmeasurable_delta_is_not_a_small_delta(self):
        self.assertFalse(severity.within_tolerance("unit_weight_lb", None, 1.0,
                                                   self.cfg))
        self.assertFalse(severity.within_tolerance("unit_weight_lb", "n/a", 1.0,
                                                   self.cfg))

    def test_unclassified_fields_default_to_individual(self):
        v = severity.classify_change("some_new_field", 1, 2, self.cfg)
        self.assertEqual(v["severity"], severity.INDIVIDUAL)
        self.assertEqual(v["field_class"], severity.UNCLASSIFIED)

    def test_config_version_travels_with_the_verdict(self):
        v = severity.classify_change("unit_weight_lb", 100.0, 101.0, self.cfg)
        self.assertEqual(v["tolerance_config_version"],
                         severity.config_version(self.cfg))


class DormantMonetaryRuleTest(unittest.TestCase):
    """Keep-alive for a rule with no members yet.

    The canonical schema has no monetary field, so the shipped config's
    monetary class is empty. The rule is exercised against a synthetic config
    so it cannot rot while dormant: adding a field name to the class is the
    only step needed to activate it.
    """

    SYNTHETIC = {
        "version": 99,
        "tolerance": {"relative": 0.5, "absolute": {"default": 1000.0}},
        "field_classes": {"physical": ["unit_weight_lb"],
                          "monetary": ["unit_cost"]},
        "severity_by_class": {"physical": "tolerance", "monetary": "individual",
                              "unclassified": "individual"},
    }

    def test_shipped_config_keeps_the_class_present_and_empty(self):
        cfg = severity.load_config()
        classes = cfg["field_classes"]
        self.assertIn("monetary", classes,
                      "the monetary class must not be deleted while dormant")
        self.assertEqual(classes["monetary"], [],
                         "a monetary field appeared: activate the rule and "
                         "update this keep-alive test deliberately")

    def test_monetary_is_individual_at_any_size(self):
        # tolerance in the synthetic config is absurdly wide on purpose: even
        # so, a monetary change must never become bulk-approvable
        v = severity.classify_change("unit_cost", 10.00, 10.01, self.SYNTHETIC)
        self.assertEqual(v["severity"], severity.INDIVIDUAL)
        self.assertFalse(v["bulk_approvable"])
        self.assertIn("monetary_zero_tolerance", v["reasons"])

    def test_the_same_delta_on_a_physical_field_would_bulk_approve(self):
        v = severity.classify_change("unit_weight_lb", 10.00, 10.01,
                                     self.SYNTHETIC)
        self.assertTrue(v["bulk_approvable"],
                        "control: the wide tolerance really is wide, so the "
                        "monetary result above comes from the class rule")

    def test_monetary_never_enters_the_bulk_group(self):
        changes = [{"field": "unit_cost", "current": 10.0, "proposed": 10.01,
                    "sku_id": "S1"},
                   {"field": "unit_weight_lb", "current": 10.0,
                    "proposed": 10.01, "sku_id": "S1"}]
        split = severity.group_for_review(changes, self.SYNTHETIC)
        self.assertEqual([e["field"] for e in split["bulk"]], ["unit_weight_lb"])
        self.assertEqual([e["field"] for e in split["individual"]], ["unit_cost"])


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def seed(self, sku, value, source="jan.csv", batch="b1"):
        return rs.record_batch(
            self.conn, [{"sku_id": sku, "unit_weight_lb": value,
                         "source_file": source}], batch, EFF)

    def approved(self, sku, value, source="jan.csv", batch="b1"):
        self.seed(sku, value, source, batch)
        oid = self.conn.execute(
            "SELECT id FROM observations WHERE sku_id=? ORDER BY id DESC LIMIT 1",
            (sku,)).fetchone()["id"]
        rs.approve_change(self.conn, oid, "seed-reviewer")
        return oid

    def test_a_first_time_observation_is_not_a_proposed_change(self):
        self.seed("S1", 100.0)
        self.assertEqual(rq.proposed_changes(self.conn), [])

    def test_a_change_to_an_approved_field_is_a_proposed_change(self):
        self.approved("S1", 100.0)
        self.seed("S1", 101.0, "jul.csv", "b2")
        changes = rq.proposed_changes(self.conn)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["current_value"], "100.0")
        self.assertEqual(changes[0]["value"], "101.0")

    def test_clean_refresh_is_one_card_and_one_act(self):
        """800 within-tolerance changes: one group card, one logged act."""
        for i in range(800):
            self.approved(f"SKU-{i:04d}", 100.0)
        for i in range(800):
            self.seed(f"SKU-{i:04d}", 101.0, "jul.csv", "refresh-2026-07")

        queue = rq.flag_queue(self.conn)
        self.assertEqual(len(queue["groups"]), 1, "must collapse to ONE card")
        card = queue["groups"][0]
        self.assertEqual(card["bulk_count"], 800)
        self.assertEqual(card["individual_count"], 0)
        self.assertEqual(card["sku_count"], 800)
        self.assertIn("800 fields within tolerance", rq.group_label(card))

        act_id = rs.bulk_approve(
            self.conn, [m["id"] for m in card["bulk_members"]], "mchen",
            scope=rq.group_label(card), batch_id=card["batch_id"],
            tolerance_config_version=card["tolerance_config_version"])

        acts = rs.act_log(self.conn, act_id)
        self.assertEqual(len(acts), 1, "one act, not 800")
        self.assertEqual(acts[0]["member_count"], 800)
        self.assertEqual(acts[0]["kind"], "bulk_approve")
        # 800 approvals plus 800 supersessions of the values they replace
        self.assertEqual(acts[0]["events_written"], 1600)
        # and the queue is now empty
        self.assertEqual(rq.flag_queue(self.conn)["groups"], [])

    def test_bulk_approval_records_the_tolerance_config_version(self):
        self.approved("S1", 100.0)
        self.seed("S1", 101.0, "jul.csv", "b2")
        card = rq.flag_queue(self.conn)["groups"][0]
        rs.bulk_approve(self.conn, [m["id"] for m in card["bulk_members"]],
                        "mchen", tolerance_config_version=7)
        versions = {r["tolerance_config_version"] for r in self.conn.execute(
            "SELECT tolerance_config_version FROM observation_events "
            "WHERE status='approved' AND act_id IS NOT NULL")}
        self.assertEqual(versions, {7})

    def test_bulk_reason_is_optional_but_individual_reasons_are_not(self):
        self.approved("S1", 100.0)
        self.seed("S1", 101.0, "jul.csv", "b2")
        card = rq.flag_queue(self.conn)["groups"][0]
        act = rs.bulk_approve(self.conn, [m["id"] for m in card["bulk_members"]],
                              "mchen", reason_code=None)
        self.assertIsNotNone(act)
        with self.assertRaises(ValueError):
            rs.reject(self.conn, card["bulk_members"][0]["id"], "mchen", "")

    def test_approval_supersedes_the_value_it_replaces(self):
        old = self.approved("S1", 100.0)
        self.seed("S1", 101.0, "jul.csv", "b2")
        new = rq.proposed_changes(self.conn)[0]["id"]
        rs.approve_change(self.conn, new, "mchen", "source data wrong")
        self.assertEqual(rs.status_of(self.conn, old), rs.STATUS_SUPERSEDED)
        self.assertEqual(rs.status_of(self.conn, new), rs.STATUS_APPROVED)
        self.assertEqual(rs.current_value(self.conn, "S1", "unit_weight_lb"),
                         "101.0")

    def test_outside_tolerance_lands_on_an_individual_card(self):
        self.approved("S1", 100.0)
        self.seed("S1", 140.0, "jul.csv", "b2")
        queue = rq.flag_queue(self.conn)
        self.assertEqual(len(queue["individual"]), 1)
        self.assertIn("outside_tolerance", queue["individual"][0]["reasons"])

    def test_conflicts_are_one_card_per_sku_field_not_per_file_pair(self):
        for source in ("a.csv", "b.csv", "c.csv"):
            rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb":
                                         {"a.csv": 19.6, "b.csv": 20.4,
                                          "c.csv": 21.9}[source],
                                         "source_file": source}], "b1",
                            {source: (MAR, rs.DECLARED)})
        conflicts = rq.open_conflicts(self.conn)
        self.assertEqual(len(conflicts), 1, "three sources, still one card")
        self.assertEqual(len(conflicts[0]["members"]), 3)

    def test_conflicts_never_enter_the_bulk_group(self):
        self.approved("S1", 100.0)
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 100.5,
                                     "source_file": "x.csv"}], "b2", EFF)
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 101.0,
                                     "source_file": "y.csv"}], "b2", EFF)
        queue = rq.flag_queue(self.conn)
        self.assertEqual(queue["groups"], [])
        self.assertEqual(len(queue["conflicts"]), 1)

    def test_resolving_a_conflict_approves_one_and_rejects_the_rest(self):
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 19.6,
                                     "source_file": "a.csv"}], "b1", EFF)
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 20.4,
                                     "source_file": "b.csv"}], "b1", EFF)
        members = rq.open_conflicts(self.conn)[0]["members"]
        chosen, other = members[0]["id"], members[1]["id"]
        act = rs.resolve_conflict(self.conn, chosen, [other], "mchen",
                                  "customer confirmed spec")
        self.assertEqual(rs.status_of(self.conn, chosen), rs.STATUS_APPROVED)
        self.assertEqual(rs.status_of(self.conn, other), rs.STATUS_REJECTED)
        self.assertEqual(rs.act_log(self.conn, act)[0]["member_count"], 2)

    def test_resolving_a_conflict_requires_a_reason(self):
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 1.0,
                                     "source_file": "a.csv"}], "b1", EFF)
        with self.assertRaises(ValueError):
            rs.resolve_conflict(self.conn, 1, [], "mchen", "")


class CorroborationTest(unittest.TestCase):
    """An observation restating the approved value is corroboration, not a
    change. It is recorded with full provenance and never queued."""

    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    PROVENANCE = {"vendorD.csv": {"field_columns": {"unit_weight_lb": "WT",
                                                    "unit_length_in": "LEN"},
                                  "field_confidence": {"unit_weight_lb": 0.93}}}

    def send_file(self, weight, batch, source="vendorD.csv", row=7):
        """Ingest one file as the merge node would, provenance and all."""
        return rs.record_batch(
            self.conn,
            [{"sku_id": "S1", "unit_weight_lb": weight, "unit_length_in": 12.0,
              "source_file": source, "source_row": row}],
            batch, {source: (MAR, rs.DECLARED)}, self.PROVENANCE)

    def approve_everything(self, reviewer="jordan"):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM observation_status WHERE status='proposed'")]
        rs.bulk_approve(self.conn, ids, reviewer)

    def test_resending_an_identical_file_creates_no_cards(self):
        """The reported defect, end to end: approve a file, resend it
        unchanged, and the queue must stay empty."""
        self.send_file(19.6, "b1")
        self.approve_everything()
        before = self.conn.execute(
            "SELECT COUNT(*) c FROM observations").fetchone()["c"]

        self.send_file(19.6, "b2")   # byte-identical resend

        queue = rq.flag_queue(self.conn)
        self.assertEqual(queue["groups"], [], "no group card")
        self.assertEqual(queue["individual"], [], "no individual card")
        self.assertEqual(queue["conflicts"], [], "no conflict card")
        self.assertEqual(rq.proposed_changes(self.conn), [])

        after = self.conn.execute(
            "SELECT COUNT(*) c FROM observations").fetchone()["c"]
        self.assertEqual(after, before * 2,
                         "the observations must still be recorded")

    def test_the_corroborating_observations_are_retrievable(self):
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.6, "b2", source="vendorD.csv", row=9)

        corroborating = rq.corroborating_observations(self.conn, batch_id="b2")
        fields = sorted(o["field"] for o in corroborating)
        self.assertEqual(fields, ["unit_length_in", "unit_weight_lb"])

    def test_corroboration_keeps_its_provenance(self):
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.6, "b2", row=42)
        weight = [o for o in rq.corroborating_observations(self.conn, batch_id="b2")
                  if o["field"] == "unit_weight_lb"][0]
        self.assertEqual(weight["source_cell"], "WT#row42")
        self.assertEqual(weight["confidence"], 0.93)
        self.assertEqual(weight["effective_at_source"], rs.DECLARED)

    def test_a_real_change_still_produces_a_card(self):
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.8, "b2")
        changes = rq.proposed_changes(self.conn)
        self.assertEqual([c["field"] for c in changes], ["unit_weight_lb"],
                         "the weight moved; the length did not")

    def test_the_same_measurement_written_differently_is_corroboration(self):
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.60, "b2")
        self.assertEqual(rq.proposed_changes(self.conn), [],
                         "19.60 and 19.6 are one measurement, not a change")

    def test_a_tiny_real_change_is_still_a_change(self):
        """Tolerance decides how a change may be approved, never whether it is
        one. A movement inside tolerance must still reach the queue, as a
        bulk-approvable card rather than as nothing."""
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.61, "b2")
        changes = rq.proposed_changes(self.conn)
        self.assertEqual([c["field"] for c in changes], ["unit_weight_lb"])
        queue = rq.flag_queue(self.conn)
        self.assertEqual(sum(g["bulk_count"] for g in queue["groups"]), 1)

    def test_corroboration_does_not_manufacture_a_conflict_later(self):
        """A corroborating observation stays proposed. Left in the conflict
        query it would disagree with the next genuine change and produce a
        conflict between a source and history, which is not a conflict."""
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(19.6, "b2")           # corroboration
        self.send_file(21.0, "b3")           # a real later change

        queue = rq.flag_queue(self.conn)
        self.assertEqual(queue["conflicts"], [], "no phantom conflict")
        self.assertEqual([c["value"] for c in rq.proposed_changes(self.conn)
                          if c["field"] == "unit_weight_lb"], ["21.0"])

    def test_two_sources_genuinely_disagreeing_is_still_a_conflict(self):
        self.send_file(19.6, "b1")
        self.approve_everything()
        self.send_file(20.4, "b2", source="vendorE.csv")
        self.send_file(21.9, "b2", source="vendorF.csv")
        conflicts = rq.open_conflicts(self.conn)
        weights = [c for c in conflicts if c["field"] == "unit_weight_lb"]
        self.assertEqual(len(weights), 1)
        self.assertEqual(sorted(m["value"] for m in weights[0]["members"]),
                         ["20.4", "21.9"])

    def test_first_time_observations_are_not_corroboration(self):
        self.send_file(19.6, "b1")
        self.assertEqual(rq.corroborating_observations(self.conn), [],
                         "nothing is approved yet, so nothing corroborates")


class TierFlipTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def approve_full_sku(self, sku, weight):
        rec = {"sku_id": sku, "unit_weight_lb": weight, "unit_length_in": 12.0,
               "unit_width_in": 6.0, "unit_height_in": 4.0,
               "source_file": "jan.csv"}
        rs.record_batch(self.conn, [rec], "b1", EFF)
        for row in self.conn.execute("SELECT id FROM observations WHERE sku_id=?",
                                     (sku,)):
            rs.approve_change(self.conn, row["id"], "seed")

    def test_crossing_a_line_is_detected(self):
        self.approve_full_sku("S1", 19.5)
        before, after, changed = rq.tier_flip(self.conn, "S1",
                                              "unit_weight_lb", 20.5)
        self.assertEqual((before, after), ("Large Standard", "Heavy Standard"))
        self.assertTrue(changed)

    def test_staying_inside_a_tier_is_not_a_flip(self):
        self.approve_full_sku("S1", 10.0)
        _, _, changed = rq.tier_flip(self.conn, "S1", "unit_weight_lb", 11.0)
        self.assertFalse(changed)

    def test_incomplete_measurements_give_unknown_not_false(self):
        rs.record_batch(self.conn, [{"sku_id": "S2", "unit_weight_lb": 10.0,
                                     "source_file": "jan.csv"}], "b1", EFF)
        oid = self.conn.execute("SELECT id FROM observations WHERE sku_id='S2'"
                                ).fetchone()["id"]
        rs.approve_change(self.conn, oid, "seed")
        _, _, changed = rq.tier_flip(self.conn, "S2", "unit_weight_lb", 60.0)
        self.assertIsNone(changed, "unknown must not be reported as no flip")


class HumanOverrideTest(unittest.TestCase):
    """kind, basis snapshot, invalidation and precedence."""

    def setUp(self):
        self.conn = rs.open_store(":memory:")
        self.basis = {"unit_weight_lb": 19.5, "unit_length_in": 12.0,
                      "unit_width_in": 6.0, "unit_height_in": 4.0}

    def tearDown(self):
        self.conn.close()

    def seed_measurements(self, sku="S1", weight=19.5):
        rec = {"sku_id": sku, "source_file": "jan.csv", **self.basis}
        rec["unit_weight_lb"] = weight
        rs.record_batch(self.conn, [rec], "b1", EFF)
        for row in self.conn.execute(
                "SELECT id FROM observations WHERE sku_id=? AND kind=?",
                (sku, rs.KIND_SOURCE)):
            rs.approve_change(self.conn, row["id"], "seed")

    def override_tier(self, sku="S1", tier="Heavy Standard", basis=None):
        oid = rs.record_observation(
            self.conn, sku, rs.TIER_FIELD, tier, "review_app", "b1",
            effective_at=JUN, effective_at_source=rs.DECLARED,
            kind=rs.KIND_HUMAN, basis=basis if basis is not None else self.basis,
            declared_by="sam")
        rs.approve_change(self.conn, oid, "mchen", "customer confirmed spec")
        return oid

    def test_kind_distinguishes_human_from_source(self):
        self.seed_measurements()
        oid = self.override_tier()
        kinds = {r["field"]: r["kind"] for r in self.conn.execute(
            "SELECT field, kind FROM observations")}
        self.assertEqual(kinds["tier"], rs.KIND_HUMAN)
        self.assertEqual(kinds["unit_weight_lb"], rs.KIND_SOURCE)
        self.assertIsNotNone(oid)

    def test_a_human_observation_must_carry_its_basis(self):
        with self.assertRaises(ValueError):
            rs.record_observation(self.conn, "S1", rs.TIER_FIELD, "Large Standard",
                                  "review_app", "b1", effective_at=JUN,
                                  effective_at_source=rs.DECLARED,
                                  kind=rs.KIND_HUMAN, basis=None,
                                  declared_by="sam")

    def test_basis_snapshot_is_stored_as_given(self):
        self.seed_measurements()
        oid = self.override_tier()
        row = self.conn.execute("SELECT basis FROM observations WHERE id=?",
                                (oid,)).fetchone()
        self.assertEqual(json.loads(row["basis"])["unit_weight_lb"], 19.5)

    def test_override_returns_to_the_queue_when_its_basis_changes(self):
        """The rule, end to end: override a tier, then approve a weight change
        that crosses a line, and the override must be back in the queue."""
        self.seed_measurements(weight=19.5)
        oid = self.override_tier(tier="Heavy Standard")
        self.assertEqual(rs.status_of(self.conn, oid), rs.STATUS_APPROVED)

        # a new weight arrives that crosses the 20 lb line, and is approved
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 20.5,
                                     "source_file": "jul.csv"}], "b2", EFF)
        new = self.conn.execute(
            "SELECT id FROM observations WHERE sku_id='S1' AND field='unit_weight_lb'"
            " ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rs.approve_change(self.conn, new, "mchen", "measurement corrected at dock")

        self.assertEqual(rs.status_of(self.conn, oid), rs.STATUS_PROPOSED,
                         "the override must not survive its evidence")
        stale = rq.invalidated_overrides(self.conn)
        self.assertEqual([s["id"] for s in stale], [oid])
        self.assertEqual(stale[0]["invalidation_reason"], rs.REASON_BASIS_CHANGED)
        # and it is visible in the queue the dashboard renders
        self.assertEqual(
            [s["id"] for s in rq.flag_queue(self.conn)["stale_overrides"]], [oid])

    def test_an_unchanged_basis_value_leaves_the_override_alone(self):
        self.seed_measurements(weight=19.5)
        oid = self.override_tier()
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 19.5,
                                     "source_file": "jul.csv"}], "b2", EFF)
        new = self.conn.execute(
            "SELECT id FROM observations WHERE sku_id='S1' AND field='unit_weight_lb'"
            " ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rs.approve_change(self.conn, new, "mchen", "rounding, trust source")
        self.assertEqual(rs.status_of(self.conn, oid), rs.STATUS_APPROVED)

    def test_unknown_basis_is_flagged_rather_than_assumed_fine(self):
        self.seed_measurements()
        oid = rs.record_observation(
            self.conn, "S1", rs.TIER_FIELD, "Heavy Standard", "legacy", "b1",
            effective_at=JUN, effective_at_source=rs.DECLARED,
            kind=rs.KIND_HUMAN, basis={}, declared_by="sam")  # no basis captured
        rs.approve_change(self.conn, oid, "mchen", "customer confirmed spec")
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 99.0,
                                     "source_file": "jul.csv"}], "b2", EFF)
        new = self.conn.execute(
            "SELECT id FROM observations WHERE sku_id='S1' AND field='unit_weight_lb'"
            " ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rs.approve_change(self.conn, new, "mchen", "source data wrong")
        self.assertEqual(rs.status_of(self.conn, oid), rs.STATUS_PROPOSED)

    def test_a_non_basis_field_does_not_invalidate(self):
        self.seed_measurements()
        oid = self.override_tier()
        rs.record_batch(self.conn, [{"sku_id": "S1", "monthly_outbound": 999,
                                     "source_file": "jul.csv"}], "b2", EFF)
        new = self.conn.execute(
            "SELECT id FROM observations WHERE field='monthly_outbound'"
            " ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rs.approve_change(self.conn, new, "mchen", "source data wrong")
        self.assertEqual(rs.status_of(self.conn, oid), rs.STATUS_APPROVED)

    # ---- precedence ----
    def test_live_override_outranks_the_computed_tier(self):
        self.seed_measurements()
        self.override_tier(tier="Heavy Standard")
        tier, source = rq.effective_tier(self.conn, "S1", "Large Standard")
        self.assertEqual((tier, source), ("Heavy Standard", "human_override"))

    def test_computed_wins_when_no_override_exists(self):
        self.seed_measurements()
        tier, source = rq.effective_tier(self.conn, "S1", "Large Standard")
        self.assertEqual((tier, source), ("Large Standard", "computed"))

    def test_computed_wins_once_the_override_is_invalidated(self):
        self.seed_measurements(weight=19.5)
        self.override_tier(tier="Heavy Standard")
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 20.5,
                                     "source_file": "jul.csv"}], "b2", EFF)
        new = self.conn.execute(
            "SELECT id FROM observations WHERE sku_id='S1' AND field='unit_weight_lb'"
            " ORDER BY id DESC LIMIT 1").fetchone()["id"]
        rs.approve_change(self.conn, new, "mchen", "measurement corrected at dock")
        tier, source = rq.effective_tier(self.conn, "S1", "Large Standard")
        self.assertEqual((tier, source), ("Large Standard", "computed"),
                         "an invalidated override must not still govern")

    def test_precedence_applied_across_a_frame_marks_its_authority(self):
        import pandas as pd
        self.seed_measurements()
        self.override_tier(tier="Heavy Standard")
        df = pd.DataFrame([{"sku_id": "S1", "tier": "Large Standard",
                            "velocity_band": "Fast", "handling_group":
                            "Large Standard / Fast"},
                           {"sku_id": "S2", "tier": "Small Standard",
                            "velocity_band": "Slow", "handling_group":
                            "Small Standard / Slow"}])
        out = rq.apply_tier_precedence(df, self.conn)
        self.assertEqual(list(out["tier"]), ["Heavy Standard", "Small Standard"])
        self.assertEqual(list(out["tier_source"]), ["human_override", "computed"])
        self.assertEqual(out["handling_group"][0], "Heavy Standard / Fast")


class AttributionTest(unittest.TestCase):
    """Attribution is a projection, so these tests are about what the store
    can and cannot honestly say."""

    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def seed(self, sku, value, source="vendorD.csv", batch="b1"):
        rs.record_batch(self.conn, [{"sku_id": sku, "unit_weight_lb": value,
                                     "source_file": source}], batch,
                        {source: (MAR, rs.DECLARED)})
        return self.conn.execute(
            "SELECT id FROM observations WHERE sku_id=? ORDER BY id DESC LIMIT 1",
            (sku,)).fetchone()["id"]

    def test_origin_names_the_source_file_for_source_derived(self):
        oid = self.seed("S1", 19.6)
        rs.approve_change(self.conn, oid, "jordan")
        entry = rq.attributed_history(self.conn, "S1", "unit_weight_lb")[0]
        self.assertEqual(entry["origin_type"], "source_derived")
        self.assertIn("vendorD.csv", entry["origin"])

    def test_decision_comes_from_the_approving_event_not_the_latest(self):
        old = self.seed("S1", 19.6)
        rs.approve_change(self.conn, old, "jordan", "customer confirmed spec")
        new = self.seed("S1", 21.0, "vendorE.csv", "b2")
        rs.approve_change(self.conn, new, "mchen", "source data wrong")
        # old is now superseded by mchen, but jordan approved it
        entry = [e for e in rq.attributed_history(self.conn, "S1",
                                                  "unit_weight_lb")
                 if e["id"] == old][0]
        self.assertEqual(entry["current_status"], rs.STATUS_SUPERSEDED)
        self.assertEqual(entry["approved_by"], "jordan")
        self.assertIn("jordan", entry["decision"])

    def test_never_approved_entries_say_so_rather_than_showing_nobody(self):
        self.seed("S1", 19.6)
        entry = rq.attributed_history(self.conn, "S1", "unit_weight_lb")[0]
        self.assertIsNone(entry["approved_by"])
        self.assertIn("never approved", entry["decision"])

    def test_bulk_member_shows_who_clicked_and_the_config_version(self):
        ids = [self.seed(f"S{i}", 19.6) for i in range(5)]
        rs.bulk_approve(self.conn, ids, "jordan", scope="vendorD refresh",
                        tolerance_config_version=3)
        entry = rq.attributed_history(self.conn, "S0", "unit_weight_lb")[0]
        self.assertEqual(entry["approved_by"], "jordan")
        self.assertEqual(entry["act_kind"], "bulk_approve")
        self.assertEqual(entry["act_member_count"], 5)
        self.assertIn("bulk of 5 members", entry["decision"])
        self.assertIn("tolerance config v3", entry["decision"])

    def test_filter_by_person(self):
        a = self.seed("S1", 19.6)
        b = self.seed("S2", 20.6)
        rs.approve_change(self.conn, a, "jordan")
        rs.approve_change(self.conn, b, "mchen")
        found = rq.attributed_entries(self.conn, person="jordan")
        self.assertEqual([e["sku_id"] for e in found], ["S1"])

    def test_filter_by_person_finds_bulk_members_too(self):
        ids = [self.seed(f"S{i}", 19.6) for i in range(3)]
        rs.bulk_approve(self.conn, ids, "jordan")
        found = rq.attributed_entries(self.conn, person="jordan")
        self.assertEqual(len(found), 3)

    def test_filter_by_source_file(self):
        self.seed("S1", 19.6, "vendorD.csv")
        self.seed("S2", 20.6, "vendorE.csv")
        found = rq.attributed_entries(self.conn, source_file="vendorD.csv")
        self.assertEqual([e["sku_id"] for e in found], ["S1"])

    def test_people_and_sources_are_listed_for_the_filters(self):
        a = self.seed("S1", 19.6, "vendorD.csv")
        rs.approve_change(self.conn, a, "jordan")
        self.assertIn("jordan", rq.known_people(self.conn))
        self.assertIn("vendorD.csv", rq.known_source_files(self.conn))

    # ---- the two attribution gaps, asserted as gaps ----
    def test_origin_names_the_cell_when_provenance_is_supplied(self):
        rs.record_batch(
            self.conn,
            [{"sku_id": "S1", "unit_weight_lb": 19.6,
              "source_file": "vendorD.csv", "source_row": 7}],
            "b1", {"vendorD.csv": (MAR, rs.DECLARED)},
            {"vendorD.csv": {"field_columns": {"unit_weight_lb": "UNIT WT"},
                             "unit_conversions": {"unit_weight_lb": "kg to lb"},
                             "field_confidence": {"unit_weight_lb": 0.93}}})
        entry = rq.attributed_history(self.conn, "S1", "unit_weight_lb")[0]
        self.assertEqual(entry["source_cell"], "UNIT WT#row7")
        self.assertIn("UNIT WT#row7", entry["origin"])
        self.assertEqual(entry["conversion_applied"], "kg to lb")
        self.assertEqual(entry["confidence"], 0.93)

    def test_origin_still_says_so_when_no_provenance_was_supplied(self):
        oid = self.seed("S1", 19.6)
        rs.approve_change(self.conn, oid, "jordan")
        entry = rq.attributed_history(self.conn, "S1", "unit_weight_lb")[0]
        self.assertIsNone(entry["source_cell"])
        self.assertIn(rq.CELL_NOT_CAPTURED, entry["origin"])

    def test_author_and_approver_are_reported_as_different_facts(self):
        """The author asserts, the approver accepts. They are the same person
        in today's UI, which is exactly why they must be stored separately."""
        oid = rs.record_observation(
            self.conn, "S1", rs.TIER_FIELD, "Heavy Standard", "review_app",
            "b1", effective_at=JUN, effective_at_source=rs.DECLARED,
            kind=rs.KIND_HUMAN, basis={"unit_weight_lb": 19.5},
            declared_by="sam")
        rs.approve_change(self.conn, oid, "jordan", "customer confirmed spec")
        entry = rq.attributed_history(self.conn, "S1", rs.TIER_FIELD)[0]
        self.assertEqual(entry["origin_type"], "human_declared")
        self.assertEqual(entry["declared_by"], "sam")
        self.assertIn("declared by sam", entry["origin"])
        self.assertEqual(entry["approved_by"], "jordan")
        self.assertNotIn("jordan", entry["origin"])

    def test_propose_by_A_approve_by_B_attributes_both_correctly(self):
        """The case the single write path had to survive: one person asserts,
        a different person approves, and neither is reported as the other."""
        oid = rs.record_observation(
            self.conn, "S9", rs.TIER_FIELD, "Large Bulky", "review_app", "b1",
            effective_at=JUN, effective_at_source=rs.DECLARED,
            kind=rs.KIND_HUMAN, basis={"unit_weight_lb": 55.0},
            declared_by="alice")
        rs.approve_change(self.conn, oid, "bob", "customer confirmed spec")

        entry = rq.attributed_history(self.conn, "S9", rs.TIER_FIELD)[0]
        self.assertEqual(entry["declared_by"], "alice")
        self.assertEqual(entry["approved_by"], "bob")
        self.assertIn("declared by alice", entry["origin"])
        self.assertIn("bob", entry["decision"])
        self.assertNotIn("bob", entry["origin"])
        self.assertNotIn("alice", entry["decision"])

    def test_both_people_find_the_entry_through_the_person_filter(self):
        oid = rs.record_observation(
            self.conn, "S9", rs.TIER_FIELD, "Large Bulky", "review_app", "b1",
            effective_at=JUN, effective_at_source=rs.DECLARED,
            kind=rs.KIND_HUMAN, basis={"unit_weight_lb": 55.0},
            declared_by="alice")
        rs.approve_change(self.conn, oid, "bob", "customer confirmed spec")
        # bob decided on it, so the decision filter finds it
        self.assertEqual([e["id"] for e in
                          rq.attributed_entries(self.conn, person="bob")], [oid])
        # alice authored it, which is a different question with its own answer
        authored = [e for e in rq.attributed_entries(self.conn)
                    if e.get("declared_by") == "alice"]
        self.assertEqual([e["id"] for e in authored], [oid])

    def test_a_human_observation_must_name_its_author(self):
        with self.assertRaises(ValueError):
            rs.record_observation(
                self.conn, "S1", rs.TIER_FIELD, "Heavy Standard", "review_app",
                "b1", effective_at=JUN, effective_at_source=rs.DECLARED,
                kind=rs.KIND_HUMAN, basis={"unit_weight_lb": 1.0},
                declared_by=None)


class OverrideLogTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_log_is_derived_from_the_store(self):
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 1.0,
                                     "source_file": "a.csv"}], "b1", EFF)
        oid = self.conn.execute("SELECT id FROM observations").fetchone()["id"]
        rs.reject(self.conn, oid, "mchen", "source data wrong")
        rows = rs.override_log_rows(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason_code"], "source data wrong")
        self.assertEqual(rows[0]["sku_id"], "S1")

    def test_export_writes_jsonl_and_is_a_projection_not_an_append(self):
        rs.record_batch(self.conn, [{"sku_id": "S1", "unit_weight_lb": 1.0,
                                     "source_file": "a.csv"}], "b1", EFF)
        oid = self.conn.execute("SELECT id FROM observations").fetchone()["id"]
        rs.reject(self.conn, oid, "mchen", "source data wrong")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "override_log.jsonl"
            self.assertEqual(rs.export_override_log(self.conn, path), 1)
            self.assertEqual(rs.export_override_log(self.conn, path), 1)
            lines = path.read_text().strip().split("\n")
            self.assertEqual(len(lines), 1, "regenerated, not appended")
            self.assertEqual(json.loads(lines[0])["sku_id"], "S1")

    def test_legacy_file_is_frozen_once_and_never_merged(self):
        with tempfile.TemporaryDirectory() as d:
            legacy = Path(d) / "override_log.jsonl"
            legacy.write_text('{"hand":"written"}\n')
            moved = rs.freeze_legacy_override_log(legacy)
            self.assertEqual(moved.name, "override_log.historical.jsonl")
            self.assertEqual(moved.read_text(), '{"hand":"written"}\n')
            self.assertFalse(legacy.exists())
            # a second call must not clobber the frozen copy
            legacy.write_text('{"derived":"later"}\n')
            again = rs.freeze_legacy_override_log(legacy)
            self.assertEqual(again.read_text(), '{"hand":"written"}\n')


if __name__ == "__main__":
    unittest.main(verbosity=2)
