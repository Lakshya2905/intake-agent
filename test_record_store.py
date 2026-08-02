"""Tests for the record store (slice 1 of docs/record_store_spec.md).

stdlib unittest, so no new pinned dependency. Run:
    python test_record_store.py

Three things are proven here, in the spec's order of importance:
  1. effective_at resolution, declared versus assumed-mtime provenance
  2. append-only: approve, reject and supersede never UPDATE or DELETE a row
  3. the current-record view, under out-of-order data dates and under a human
     decision that contradicts those dates
"""
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, date, timezone
from pathlib import Path

import record_store as rs

JAN = "2026-01-01T00:00:00+00:00"
MAR = "2026-03-01T00:00:00+00:00"
JUN = "2026-06-01T00:00:00+00:00"


def obs(conn, value, effective_at, observed_at, sku="SKU-1",
        field="unit_weight_lb", source="f.csv", batch="b1"):
    return rs.record_observation(
        conn, sku_id=sku, field=field, value=value, source_file=source,
        batch_id=batch, effective_at=effective_at,
        effective_at_source=rs.DECLARED, observed_at=observed_at)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.conn = rs.open_store(":memory:")

    def tearDown(self):
        self.conn.close()

    def snapshot(self, table):
        return [tuple(r) for r in
                self.conn.execute(f"SELECT * FROM {table} ORDER BY id")]


# ---------------- 1. effective_at and its provenance ----------------

class EffectiveAtTest(unittest.TestCase):
    def test_declared_iso_string_wins(self):
        got, src = rs.resolve_effective_at("2026-03-01", "/does/not/exist")
        self.assertEqual(src, rs.DECLARED)
        self.assertTrue(got.startswith("2026-03-01"))

    def test_declared_accepts_date_and_datetime_objects(self):
        for raw in (date(2026, 3, 1), datetime(2026, 3, 1)):
            got, src = rs.resolve_effective_at(raw, "/does/not/exist")
            self.assertEqual(src, rs.DECLARED)
            self.assertTrue(got.startswith("2026-03-01"), got)

    def test_declared_naive_datetime_is_treated_as_utc(self):
        got, _ = rs.resolve_effective_at(datetime(2026, 3, 1, 12, 0), "/x")
        self.assertEqual(got, "2026-03-01T12:00:00+00:00")

    def test_absent_declared_falls_back_to_file_mtime(self):
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as fh:
            path = fh.name
        try:
            stamp = datetime(2026, 2, 14, 9, 30, tzinfo=timezone.utc).timestamp()
            os.utime(path, (stamp, stamp))
            got, src = rs.resolve_effective_at(None, path)
            self.assertEqual(src, rs.ASSUMED_MTIME)
            self.assertEqual(got, "2026-02-14T09:30:00+00:00")
        finally:
            os.unlink(path)

    def test_ambiguous_day_month_abstains_without_evidence(self):
        # 03/04/2026 could be 3 April or 4 March. With no evidence anywhere in
        # the file, abstain and degrade to mtime rather than pick a reading.
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as fh:
            path = fh.name
        try:
            self.assertEqual(rs.resolve_declared("03/04/2026"), (None, None))
            _, src = rs.resolve_effective_at("03/04/2026", path)
            self.assertEqual(src, rs.ASSUMED_MTIME)
        finally:
            os.unlink(path)

    def test_nullish_values_fall_back(self):
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as fh:
            path = fh.name
        try:
            for raw in ("", "  ", "nan", "NaT", "None", "n/a"):
                _, src = rs.resolve_effective_at(raw, path)
                self.assertEqual(src, rs.ASSUMED_MTIME, raw)
        finally:
            os.unlink(path)

    def test_no_declared_and_no_file_is_an_error_not_a_guess(self):
        with self.assertRaises(FileNotFoundError):
            rs.resolve_effective_at(None, "/nope/missing.csv")

    def test_provenance_is_persisted_on_the_observation(self):
        conn = rs.open_store(":memory:")
        oid = rs.record_observation(
            conn, "SKU-1", "unit_weight_lb", 12.0, "f.csv", "b1",
            effective_at=MAR, effective_at_source=rs.ASSUMED_MTIME)
        row = conn.execute("SELECT * FROM observations WHERE id=?",
                           (oid,)).fetchone()
        self.assertEqual(row["effective_at_source"], rs.ASSUMED_MTIME)
        conn.close()

    def test_unknown_provenance_is_rejected(self):
        conn = rs.open_store(":memory:")
        with self.assertRaises(ValueError):
            rs.record_observation(conn, "S", "f", 1, "f.csv", "b1",
                                  effective_at=MAR,
                                  effective_at_source="vibes")
        conn.close()


class DateConventionTest(unittest.TestCase):
    """Per-file convention inference. A file's own unambiguous rows decide how
    its ambiguous rows are read; without evidence we still abstain."""

    def tmpfile(self):
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as fh:
            self.addCleanup(os.unlink, fh.name)
            return fh.name

    # --- evidence gathering ---
    def test_a_day_over_twelve_proves_day_first(self):
        self.assertEqual(rs.date_evidence("13/04/2026"), rs.DMY)

    def test_a_month_slot_over_twelve_proves_month_first(self):
        self.assertEqual(rs.date_evidence("04/13/2026"), rs.MDY)

    def test_a_value_under_twelve_both_sides_proves_nothing(self):
        self.assertIsNone(rs.date_evidence("03/04/2026"))

    def test_iso_values_carry_no_convention_evidence(self):
        self.assertIsNone(rs.date_evidence("2026-03-04"))

    def test_inference_from_a_files_unambiguous_rows(self):
        self.assertEqual(
            rs.infer_date_convention(["03/04/2026", "13/04/2026", "05/06/2026"]),
            (rs.DMY, "decisive"))
        self.assertEqual(
            rs.infer_date_convention(["03/04/2026", "04/13/2026"]),
            (rs.MDY, "decisive"))

    def test_conflicting_evidence_yields_no_convention(self):
        conv, reason = rs.infer_date_convention(["13/04/2026", "04/13/2026"])
        self.assertIsNone(conv)
        self.assertEqual(reason, "conflicting")

    def test_no_evidence_yields_no_convention(self):
        conv, reason = rs.infer_date_convention(["03/04/2026", "05/06/2026"])
        self.assertIsNone(conv)
        self.assertEqual(reason, "no_evidence")

    # --- the three provenance paths ---
    def test_path_declared_unambiguous_on_its_own(self):
        for raw, expect in (("2026-03-04", "2026-03-04"),
                            ("13/04/2026", "2026-04-13"),   # self-evident DMY
                            ("04/13/2026", "2026-04-13")):  # self-evident MDY
            got, src = rs.resolve_effective_at(raw, "/does/not/exist")
            self.assertEqual(src, rs.DECLARED, raw)
            self.assertTrue(got.startswith(expect), f"{raw} -> {got}")

    def test_path_declared_inferred_convention(self):
        convention, reason = rs.infer_date_convention(
            ["13/04/2026", "03/04/2026"])
        self.assertEqual((convention, reason), (rs.DMY, "decisive"))
        got, src = rs.resolve_effective_at("03/04/2026", "/does/not/exist",
                                           convention=convention)
        self.assertEqual(src, rs.DECLARED_INFERRED)
        self.assertTrue(got.startswith("2026-04-03"), got)  # 3 April

    def test_path_declared_inferred_the_other_way(self):
        got, src = rs.resolve_effective_at("03/04/2026", "/does/not/exist",
                                           convention=rs.MDY)
        self.assertEqual(src, rs.DECLARED_INFERRED)
        self.assertTrue(got.startswith("2026-03-04"), got)  # 4 March

    def test_path_assumed_mtime_when_convention_is_unknown(self):
        path = self.tmpfile()
        stamp = datetime(2026, 2, 14, 9, 30, tzinfo=timezone.utc).timestamp()
        os.utime(path, (stamp, stamp))
        got, src = rs.resolve_effective_at("03/04/2026", path, convention=None)
        self.assertEqual(src, rs.ASSUMED_MTIME)
        self.assertEqual(got, "2026-02-14T09:30:00+00:00")

    def test_conflicting_file_evidence_falls_through_to_mtime(self):
        path = self.tmpfile()
        convention, _ = rs.infer_date_convention(["13/04/2026", "04/13/2026"])
        _, src = rs.resolve_effective_at("03/04/2026", path,
                                         convention=convention)
        self.assertEqual(src, rs.ASSUMED_MTIME)

    def test_impossible_date_under_the_inferred_convention_abstains(self):
        path = self.tmpfile()
        # 31/02 is not a date under either reading; do not silently roll over
        _, src = rs.resolve_effective_at("31/02/2026", path, convention=rs.DMY)
        self.assertEqual(src, rs.ASSUMED_MTIME)

    def test_two_digit_years_follow_the_posix_window(self):
        got, src = rs.resolve_effective_at("13/04/26", "/x")
        self.assertEqual(src, rs.DECLARED)
        self.assertTrue(got.startswith("2026-04-13"), got)

    def test_all_three_provenances_persist_on_observations(self):
        conn = rs.open_store(":memory:")
        for source in (rs.DECLARED, rs.DECLARED_INFERRED, rs.ASSUMED_MTIME):
            oid = rs.record_observation(
                conn, "SKU-1", "unit_weight_lb", 12.0, "f.csv", "b1",
                effective_at=MAR, effective_at_source=source)
            row = conn.execute("SELECT effective_at_source FROM observations "
                               "WHERE id=?", (oid,)).fetchone()
            self.assertEqual(row["effective_at_source"], source)
        conn.close()


# ---------------- 2. append-only ----------------

class AppendOnlyTest(StoreTest):
    def test_decisions_add_events_and_leave_facts_untouched(self):
        a = obs(self.conn, 19.6, MAR, "2026-03-02T00:00:00+00:00")
        b = obs(self.conn, 20.4, JAN, "2026-03-03T00:00:00+00:00")
        c = obs(self.conn, 21.0, JUN, "2026-03-04T00:00:00+00:00")
        facts_before = self.snapshot("observations")
        events_before = self.snapshot("observation_events")

        rs.approve(self.conn, a, "reviewer-1")
        rs.reject(self.conn, b, "reviewer-1", "source data wrong")
        rs.approve(self.conn, c, "reviewer-2")
        rs.supersede(self.conn, c, "reviewer-2", "customer confirmed spec")

        # facts are byte-identical, not merely the same count
        self.assertEqual(self.snapshot("observations"), facts_before)
        # events are only appended: the earlier rows are unchanged
        events_after = self.snapshot("observation_events")
        self.assertEqual(events_after[:len(events_before)], events_before)
        self.assertEqual(len(events_after), len(events_before) + 4)

    def test_status_transitions_are_visible_without_mutation(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        self.assertEqual(rs.status_of(self.conn, a), rs.STATUS_PROPOSED)
        rs.approve(self.conn, a, "reviewer-1")
        self.assertEqual(rs.status_of(self.conn, a), rs.STATUS_APPROVED)
        rs.supersede(self.conn, a, "reviewer-1", "source data wrong")
        self.assertEqual(rs.status_of(self.conn, a), rs.STATUS_SUPERSEDED)
        # the whole trail survives
        self.assertEqual([e["status"] for e in rs.event_log(self.conn, a)],
                         [rs.STATUS_PROPOSED, rs.STATUS_APPROVED,
                          rs.STATUS_SUPERSEDED])

    def test_direct_update_on_observations_is_blocked(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        with self.assertRaises(sqlite3.DatabaseError) as ctx:
            self.conn.execute("UPDATE observations SET value='999' WHERE id=?",
                              (a,))
        self.assertIn("append-only", str(ctx.exception))

    def test_direct_delete_on_observations_is_blocked(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        with self.assertRaises(sqlite3.DatabaseError) as ctx:
            self.conn.execute("DELETE FROM observations WHERE id=?", (a,))
        self.assertIn("append-only", str(ctx.exception))

    def test_direct_update_and_delete_on_events_are_blocked(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        rs.approve(self.conn, a, "reviewer-1")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute(
                "UPDATE observation_events SET status='approved'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM observation_events")

    def test_bulk_update_cannot_slip_through(self):
        obs(self.conn, 19.6, MAR, MAR)
        obs(self.conn, 20.4, JAN, JAN)
        before = self.snapshot("observations")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE observations SET value = '0'")
        self.assertEqual(self.snapshot("observations"), before)


# ---------------- 2b. named reviewer, structurally ----------------

class NamedReviewerTest(StoreTest):
    def test_function_layer_refuses_anonymous_decisions(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        for bad in (None, "", "   "):
            with self.assertRaises(ValueError):
                rs.approve(self.conn, a, bad)

    def test_database_refuses_anonymous_decisions_too(self):
        # bypassing the function layer entirely: the CHECK still holds
        a = obs(self.conn, 19.6, MAR, MAR)
        for bad in (None, "", "   "):
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(
                    """INSERT INTO observation_events
                       (observation_id, status, decided_by, decided_at)
                       VALUES (?,?,?,?)""",
                    (a, rs.STATUS_APPROVED, bad, MAR))

    def test_proposed_events_may_be_anonymous(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        ev = rs.event_log(self.conn, a)[0]
        self.assertEqual(ev["status"], rs.STATUS_PROPOSED)
        self.assertIsNone(ev["decided_by"])

    def test_rejection_and_supersession_require_a_reason_code(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        with self.assertRaises(ValueError):
            rs.reject(self.conn, a, "reviewer-1", "")
        with self.assertRaises(ValueError):
            rs.supersede(self.conn, a, "reviewer-1", None)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO observation_events
                   (observation_id, status, decided_by, decided_at)
                   VALUES (?,?,?,?)""",
                (a, rs.STATUS_REJECTED, "reviewer-1", MAR))


# ---------------- 3. the current-record view ----------------

class CurrentRecordTest(StoreTest):
    def test_latest_approved_per_sku_field_by_data_date(self):
        # ingested in the WRONG order on purpose: the January file arrives
        # after the March one, and must not win.
        a = obs(self.conn, 19.6, MAR, "2026-03-02T00:00:00+00:00")
        b = obs(self.conn, 20.4, JAN, "2026-03-03T00:00:00+00:00")
        rs.approve(self.conn, a, "reviewer-1")
        rs.approve(self.conn, b, "reviewer-1")

        rows = rs.current_records(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], a)
        self.assertEqual(rs.current_value(self.conn, "SKU-1",
                                          "unit_weight_lb"), "19.6")

    def test_a_later_data_date_takes_over(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        rs.approve(self.conn, a, "reviewer-1")
        c = obs(self.conn, 21.0, JUN, JUN)
        rs.approve(self.conn, c, "reviewer-1")
        self.assertEqual(rs.current_records(self.conn)[0]["id"], c)

    def test_unapproved_and_rejected_are_never_current(self):
        a = obs(self.conn, 19.6, MAR, MAR)          # left proposed
        b = obs(self.conn, 20.4, JUN, JUN)
        rs.reject(self.conn, b, "reviewer-1", "source data wrong")
        self.assertEqual(rs.current_records(self.conn), [])

    def test_separate_fields_and_skus_do_not_collide(self):
        a = obs(self.conn, 19.6, MAR, MAR, sku="SKU-1", field="unit_weight_lb")
        b = obs(self.conn, 12.0, MAR, MAR, sku="SKU-1", field="unit_length_in")
        c = obs(self.conn, 44.0, MAR, MAR, sku="SKU-2", field="unit_weight_lb")
        for oid in (a, b, c):
            rs.approve(self.conn, oid, "reviewer-1")
        self.assertEqual(len(rs.current_records(self.conn)), 3)
        self.assertEqual(len(rs.current_records(self.conn, sku_id="SKU-1")), 2)

    def test_human_decision_outranks_date_ordering(self):
        """Supersede A in favour of B, where B has an EARLIER effective_at.
        B becomes current. Once a decision exists it governs, not the date."""
        a = obs(self.conn, 19.6, MAR, MAR)   # later data date
        b = obs(self.conn, 20.4, JAN, JAN)   # earlier data date
        rs.approve(self.conn, a, "reviewer-1")
        rs.approve(self.conn, b, "reviewer-1")
        self.assertEqual(rs.current_records(self.conn)[0]["id"], a)

        rs.supersede(self.conn, a, "reviewer-2", "customer confirmed spec")

        rows = rs.current_records(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], b, "earlier-dated B must now be current")
        self.assertEqual(rows[0]["value"], "20.4")
        # and A is still on the record, not deleted
        self.assertEqual(rs.status_of(self.conn, a), rs.STATUS_SUPERSEDED)
        self.assertEqual(len(rs.field_history(self.conn, "SKU-1",
                                              "unit_weight_lb")), 2)

    def test_superseding_every_candidate_leaves_no_current_record(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        rs.approve(self.conn, a, "reviewer-1")
        rs.supersede(self.conn, a, "reviewer-1", "source data wrong")
        self.assertEqual(rs.current_records(self.conn), [])

    def test_history_keeps_superseded_values_visible_forever(self):
        a = obs(self.conn, 19.6, MAR, MAR)
        b = obs(self.conn, 21.0, JUN, JUN)
        rs.approve(self.conn, a, "reviewer-1")
        rs.approve(self.conn, b, "reviewer-1")
        rs.supersede(self.conn, a, "reviewer-1", "packaging changes effective tier")
        hist = rs.field_history(self.conn, "SKU-1", "unit_weight_lb")
        self.assertEqual([r["value"] for r in hist], ["21.0", "19.6"])
        self.assertEqual([r["status"] for r in hist],
                         [rs.STATUS_APPROVED, rs.STATUS_SUPERSEDED])


# ---------------- 4. batch ingest and conflict detection ----------------

class BatchAndConflictTest(StoreTest):
    EFF = {"a.csv": (MAR, rs.DECLARED), "b.csv": (JAN, rs.ASSUMED_MTIME)}

    def rec(self, sku, weight, source):
        return {"sku_id": sku, "unit_weight_lb": weight,
                "unit_length_in": 12.0, "source_file": source}

    def test_batch_writes_one_observation_per_present_field(self):
        n = rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv")],
                            "batch-1", self.EFF)
        self.assertEqual(n, 2)  # weight and length, not source_file
        rows = self.conn.execute("SELECT field FROM observations").fetchall()
        self.assertEqual(sorted(r["field"] for r in rows),
                         ["unit_length_in", "unit_weight_lb"])

    def test_every_observation_gets_its_proposed_event(self):
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv")],
                        "batch-1", self.EFF)
        counts = self.conn.execute(
            "SELECT COUNT(*) c FROM observations o WHERE NOT EXISTS "
            "(SELECT 1 FROM observation_events e WHERE e.observation_id=o.id)"
        ).fetchone()
        self.assertEqual(counts["c"], 0)

    def test_absent_values_are_never_invented(self):
        rec = {"sku_id": "S1", "unit_weight_lb": None,
               "unit_length_in": float("nan"), "source_file": "a.csv"}
        self.assertEqual(rs.record_batch(self.conn, [rec], "b1", self.EFF), 0)

    def test_rows_without_identity_are_skipped(self):
        rec = {"sku_id": None, "unit_weight_lb": 19.6, "source_file": "a.csv"}
        self.assertEqual(rs.record_batch(self.conn, [rec], "b1", self.EFF), 0)

    def test_provenance_rides_from_the_file_map(self):
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv"),
                                    self.rec("S2", 20.4, "b.csv")],
                        "b1", self.EFF)
        got = {r["source_file"]: r["effective_at_source"] for r in
               self.conn.execute("SELECT DISTINCT source_file, "
                                 "effective_at_source FROM observations")}
        self.assertEqual(got, {"a.csv": rs.DECLARED, "b.csv": rs.ASSUMED_MTIME})

    def test_conflict_detected_across_two_files(self):
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv"),
                                    self.rec("S1", 20.4, "b.csv")],
                        "b1", self.EFF)
        conflicts = rs.detect_conflicts(self.conn, "b1")
        self.assertIn(("S1", "unit_weight_lb"), conflicts)
        self.assertEqual(conflicts[("S1", "unit_weight_lb")], ["19.6", "20.4"])
        # the agreeing field is not a conflict
        self.assertNotIn(("S1", "unit_length_in"), conflicts)

    def test_agreeing_duplicates_are_not_conflicts(self):
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv"),
                                    self.rec("S1", 19.6, "b.csv")],
                        "b1", self.EFF)
        self.assertEqual(rs.detect_conflicts(self.conn, "b1"), {})

    def test_conflicts_are_scoped_to_their_batch(self):
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv")],
                        "b1", self.EFF)
        rs.record_batch(self.conn, [self.rec("S1", 20.4, "b.csv")],
                        "b2", self.EFF)
        self.assertEqual(rs.detect_conflicts(self.conn, "b1"), {})
        self.assertEqual(rs.detect_conflicts(self.conn, "b2"), {})

    def test_annotation_marks_every_row_of_a_conflicted_sku(self):
        import pandas as pd
        df = pd.DataFrame([
            {"sku_id": "S1", "validation_flags": "", "source_file": "a.csv"},
            {"sku_id": "S1", "validation_flags": "", "source_file": "b.csv"},
            {"sku_id": "S2", "validation_flags": "", "source_file": "a.csv"}])
        out = rs.annotate_conflicts(df, {("S1", "unit_weight_lb"): ["19.6", "20.4"]})
        self.assertEqual(list(out["validation_flags"]),
                         ["conflict:unit_weight_lb", "conflict:unit_weight_lb", ""])

    def test_annotation_preserves_existing_flags(self):
        import pandas as pd
        df = pd.DataFrame([{"sku_id": "S1",
                            "validation_flags": "missing:monthly_outbound"}])
        out = rs.annotate_conflicts(df, {("S1", "unit_weight_lb"): ["1", "2"]})
        self.assertEqual(out["validation_flags"][0],
                         "missing:monthly_outbound;conflict:unit_weight_lb")

    def test_conflict_flagging_never_picks_a_value(self):
        # both values remain observations; nothing is superseded or approved
        rs.record_batch(self.conn, [self.rec("S1", 19.6, "a.csv"),
                                    self.rec("S1", 20.4, "b.csv")],
                        "b1", self.EFF)
        statuses = [r["status"] for r in self.conn.execute(
            "SELECT status FROM observation_status WHERE field='unit_weight_lb'")]
        self.assertEqual(statuses, [rs.STATUS_PROPOSED, rs.STATUS_PROPOSED])
        self.assertEqual(rs.current_records(self.conn), [])


class AsOfColumnTest(unittest.TestCase):
    def test_recognized_headers(self):
        for header in ("As Of", "as_of_date", "Data Date", "Effective Date",
                       "Snapshot Date"):
            self.assertEqual(rs.find_as_of_column(["sku", header]), header)

    def test_unrelated_date_columns_are_not_claimed(self):
        for header in ("Ship Date", "Created", "Due Date", "Birthday"):
            self.assertIsNone(rs.find_as_of_column(["sku", header]), header)

    def test_file_without_an_as_of_column_falls_back_to_mtime(self):
        import pandas as pd
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as fh:
            path = fh.name
        try:
            df = pd.DataFrame([{"sku": "S1", "Ship Date": "03/04/2026"}])
            _, src = rs.file_effective_at(df, path)
            self.assertEqual(src, rs.ASSUMED_MTIME)
        finally:
            os.unlink(path)

    def test_as_of_column_uses_the_files_own_convention(self):
        import pandas as pd
        df = pd.DataFrame([{"As Of": "03/04/2026"}, {"As Of": "13/04/2026"}])
        got, src = rs.file_effective_at(df, "/does/not/exist")
        self.assertEqual(src, rs.DECLARED_INFERRED)
        self.assertTrue(got.startswith("2026-04-03"), got)  # 3 April


if __name__ == "__main__":
    unittest.main(verbosity=2)
