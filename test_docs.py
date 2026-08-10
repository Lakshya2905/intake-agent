"""Documentation integrity.

Every check here exists because the thing it checks drifted. The README's
pasted gate output went stale by one line, and the demo banner undercounted
the frozen eval sets, because nothing compared prose to reality. Prose that
claims a number is a claim, and claims are testable.

docs/eval_v1_spec.md and docs/eval_v3_spec.md are RETROSPECTIVE specs: written
after the freeze from the frozen files. Their whole value rests on not
contradicting them, so that is asserted rather than trusted.

docs/EVALS.md is the overview, and it quotes the floors and baselines of every
gating metric. Those live in eval_harness.py, so the doc is diffed against the
harness rather than proofread against it.
"""
import ast
import pathlib
import re
import unittest

import pandas as pd

import demo
import eval_harness as eh
import units
from extractor import extract

ROOT = pathlib.Path(__file__).parent
README = (ROOT / "README.md").read_text()
V1_SPEC = (ROOT / "docs" / "eval_v1_spec.md").read_text()
V3_SPEC = (ROOT / "docs" / "eval_v3_spec.md").read_text()
EVALS = (ROOT / "docs" / "EVALS.md").read_text()

# v1's three frozen sources, in the order the spec presents them.
V1_SOURCES = ("eval_vendorD.xlsx", "eval_vendorE.csv", "eval_wmsF.csv")


def _prose(text):
    """Whitespace-collapsed, so a claim can be asserted without the assertion
    depending on where the paragraph happened to wrap."""
    return " ".join(text.split())


V1_PROSE = _prose(V1_SPEC)


def _read_source(name):
    p = ROOT / "eval" / "incoming" / name
    return pd.read_excel(p) if p.suffix == ".xlsx" else pd.read_csv(p)


def _table_rows(text, heading):
    """Content cells of every pipe-table row under a heading, header excluded."""
    body = text.split(heading, 1)[1].split("\n## ", 1)[0]
    rows = []
    for line in body.split("\n"):
        line = line.strip()
        if not line.startswith("|") or set(line) <= set("|- "):
            continue
        rows.append([c.strip() for c in line.split("|")[1:-1]])
    return rows[1:]


def _gating_limits():
    """Every gating metric in the harness as {name: (kind, limit)}."""
    limits = {}
    for source, kind in ((eh.FLOORS, "floor"), (eh.FLOORS_V2, "floor"),
                         (eh.FLOORS_V3, "floor"), (eh.FLOORS_STORAGE, "floor"),
                         (eh.CEILINGS_V2, "ceiling"),
                         (eh.CEILINGS_V3, "ceiling")):
        for name, limit in source.items():
            limits[name] = (kind, limit)
    return limits


class V1SpecMatchesTheFrozenFilesTest(unittest.TestCase):
    """Same contract as the v3 spec test: the files are right, the prose is
    the thing that can be wrong. v1 is the set with the most numbers in it and
    the least reason to be trusted from memory, since it was documented years
    of commits after it was frozen."""

    @classmethod
    def setUpClass(cls):
        cls.key = pd.read_csv(ROOT / "eval" / "answer_key.csv")

    def test_the_set_totals_match_the_answer_key(self):
        key = self.key
        tail = key[(~key["expected_blocked"]) & key["true_near_boundary"]]
        for label, value in (("records", len(key)),
                             ("near-boundary by truth",
                              int(key["true_near_boundary"].sum())),
                             ("expected_blocked",
                              int(key["expected_blocked"].sum())),
                             ("graded tail, near-boundary and not blocked",
                              len(tail))):
            self.assertIn(f"| {label} | {value} |", V1_SPEC,
                          f"{label} is not {value} in the spec")

    def test_the_tier_distribution_matches_the_answer_key(self):
        counts = self.key["true_tier"].value_counts()
        for tier, n in counts.items():
            self.assertIn(f"| {tier} | {n} |", V1_SPEC, tier)
        self.assertEqual(
            len(_table_rows(V1_SPEC, "Tier distribution in the key:")),
            len(counts), "the spec lists a tier the key does not contain")

    def test_it_names_every_blocked_sku_and_no_other(self):
        blocked = sorted(self.key[self.key["expected_blocked"]]["sku_id"])
        for sku in blocked:
            self.assertIn(sku, V1_SPEC, f"{sku} is blocked and unnamed")
        listed = set(re.findall(r"\b(?:DDD|EEE|FFF)-\d{4}\b", V1_SPEC))
        self.assertEqual(listed, set(blocked),
                         "the spec names a v1 SKU that is not a blocked one")

    def test_each_source_states_its_real_row_count(self):
        for name in V1_SOURCES:
            rows = len(_read_source(name))
            self.assertIn(f"### {name}, {rows} rows", V1_SPEC, name)
            self.assertIn(f"{rows} rows", V1_SPEC.split("## The three sources")[0],
                          f"{name} row count wrong in the structure block")

    def test_each_source_states_its_real_near_boundary_count(self):
        prefixes = dict(zip(V1_SOURCES, ("DDD", "EEE", "FFF")))
        for name, prefix in prefixes.items():
            rows = self.key[self.key["sku_id"].str.startswith(prefix)]
            n = int(rows["true_near_boundary"].sum())
            section = V1_SPEC.split(f"### {name},")[1].split("###")[0]
            self.assertIn(f"{n} of its records are near-boundary", section,
                          f"{name} claims the wrong near-boundary count")

    def test_the_unit_provenance_it_claims_is_what_the_extractor_reports(self):
        """Which columns state a unit is a fact about the frozen bytes, and it
        is the fact the 62.2 percent line rests on."""
        flagged = 0
        for name in V1_SOURCES:
            frame = _read_source(name)
            out, report = extract(frame, source_name=name)
            self.assertEqual(report["unmapped_columns"], [], name)
            self.assertEqual(report["missing_required_fields"], [], name)
            provenance = report["field_unit_source"]
            assumed = sorted(f for f, p in provenance.items() if p == "assumed")
            section = V1_SPEC.split(f"### {name},")[1].split("###")[0]
            if assumed:
                rows = int(out[assumed].notna().any(axis=1).sum())
                flagged += rows
                self.assertIn("ASSUMED", section,
                              f"{name} has assumed units and the spec omits it")
                self.assertIn(f"{rows} rows", section, name)
            else:
                self.assertNotIn("ASSUMED", section,
                                 f"{name} assumes nothing; the spec says it does")
        self.assertIn(f"exactly {flagged} of the {len(self.key)} records",
                      V1_PROSE,
                      "the unit-assumption total does not match the sources")

    def test_the_source_column_count_it_claims_is_real(self):
        columns = sum(len(_read_source(n).columns) for n in V1_SOURCES)
        self.assertIn(f"{columns} source columns", V1_PROSE)

    def test_every_injected_boundary_pair_appears_with_its_real_value(self):
        """Parsed out of eval_build.py rather than imported: importing it would
        run it, and running it writes to the frozen directory."""
        tree = ast.parse((ROOT / "eval_build.py").read_text())
        pairs = next(ast.literal_eval(node.value) for node in ast.walk(tree)
                     if isinstance(node, ast.Assign)
                     and getattr(node.targets[0], "id", "") == "BOUNDARY_CASES")
        for weight, length in pairs:
            self.assertIn(f"({weight}, {length})", V1_SPEC,
                          f"boundary pair ({weight}, {length}) is missing")
        self.assertIn("Fifteen (weight_lb, length_in) pairs", V1_PROSE)
        self.assertEqual(len(pairs), 15)
        self.assertIn(f"{len(pairs) * len(V1_SOURCES)} records in total",
                      V1_PROSE)

    def test_the_injected_counts_it_quotes_match_the_key(self):
        """Vendor E states weight in lb and length in inches, so its injected
        rows can be identified by value without re-deriving the build logic."""
        tree = ast.parse((ROOT / "eval_build.py").read_text())
        pairs = next(ast.literal_eval(node.value) for node in ast.walk(tree)
                     if isinstance(node, ast.Assign)
                     and getattr(node.targets[0], "id", "") == "BOUNDARY_CASES")
        frame = _read_source("eval_vendorE.csv")
        injected = frame[[(w, l) in set(pairs)
                          for w, l in zip(frame["UNIT WT"], frame["L"])]]
        self.assertEqual(len(injected), len(pairs), "injected rows not located")

        key = self.key.set_index("sku_id")
        near = [sku for sku in injected["PART NO"]
                if bool(key.loc[sku, "true_near_boundary"])]
        per_vendor = len(V1_SOURCES)
        self.assertIn(f"{len(near) * per_vendor} are near-boundary by truth",
                      V1_PROSE)
        total_near = int(self.key["true_near_boundary"].sum())
        self.assertIn(f"further {total_near - len(near) * per_vendor} records",
                      V1_PROSE)

        clear = [sku for sku in injected["PART NO"] if sku not in near]
        self.assertIn(f"The {len(clear) * per_vendor} injected records that are "
                      f"NOT near-boundary", V1_PROSE)
        clear_section = _prose(V1_PROSE.split("NOT near-boundary")[1])
        for sku in clear:
            weight = key.loc[sku, "true_weight_lb"]
            length = float(injected.set_index("PART NO").loc[sku, "L"])
            self.assertIn(f"({weight}, {length})", clear_section,
                          f"{sku}'s pair is not listed among the clear ones")

    def test_the_boundary_table_labels_match_the_margin_arithmetic(self):
        """Each row claims which lines its pairs sit against. The margin is
        5 percent in classify_tier, so the claim is arithmetic, not opinion."""
        from classifier import classify_tier
        rows = _table_rows(V1_SPEC,
                           "## Boundary cases: what was injected, and what landed")
        self.assertEqual(len(rows), 5)
        for label, pairs_cell in rows:
            lines = [float(n) for n in re.findall(r"(\d+) (?:lb|in)", label)]
            self.assertTrue(lines, f"row {label!r} names no line")
            for weight, length in re.findall(r"\(([\d.]+), ([\d.]+)\)",
                                             pairs_cell):
                weight, length = float(weight), float(length)
                near = {line for line in lines
                        for value in (weight, length)
                        if abs(line - value) / line <= 0.05}
                self.assertEqual(near, set(lines),
                                 f"({weight}, {length}) is not within the "
                                 f"margin of every line {label!r} claims")
                self.assertIsNotNone(
                    classify_tier(weight, length, round(length * 0.5, 1),
                                  round(length * 0.3, 1))["tier"])

    def test_the_length_plus_girth_figures_it_quotes_are_real(self):
        """The twelve clear records are explained by a derived quantity, so the
        derivation is checked rather than described."""
        from classifier import sku_metrics
        section = V1_PROSE.split("NOT near-boundary")[1]
        for weight, length in ((47.5, 59.0), (48.5, 59.8),
                               (146.0, 99.0), (149.5, 100.5)):
            metrics = sku_metrics(weight, length, round(length * 0.5, 1),
                                  round(length * 0.3, 1))
            self.assertIn(f"{metrics['length_plus_girth']:.1f}", section,
                          f"({weight}, {length}) quotes the wrong "
                          f"length-plus-girth")

    def test_the_floors_it_quotes_match_the_harness(self):
        self.assertEqual(eh.FLOORS["tier_accuracy_overall"], 0.95)
        self.assertEqual(eh.FLOORS["tier_accuracy_near_boundary"], 0.90)
        self.assertEqual(eh.FLOORS["boundary_flag_recall"], 0.95)
        self.assertEqual(eh.FLOORS["blocked_correctness"], 0.95)
        for metric, floor in eh.FLOORS.items():
            line = [l for l in V1_SPEC.split("\n") if l.startswith(f"- {metric}:")]
            self.assertTrue(line, f"the spec does not document {metric}")
            block = V1_SPEC.split(f"- {metric}:")[1].split("\n-")[0]
            self.assertIn(f"floor {floor:.2f}", block,
                          f"{metric} quotes the wrong floor")
        self.assertEqual(len(eh.FLOORS), 4)

    def test_it_does_not_claim_v1_grades_a_velocity_band(self):
        """The key has no band column and the harness scores none. The spec
        says so, and this fails if either changes."""
        key_columns = set(self.key.columns)
        self.assertEqual(key_columns & {"true_velocity_band", "true_band"}, set())
        self.assertIn("THE VELOCITY BAND", V1_SPEC)


class EvalsOverviewMatchesTheHarnessTest(unittest.TestCase):
    """The overview is the doc a stranger reads first, and every number in it
    is a floor, a ceiling or a baseline that lives in code."""

    GAPS = ("conflict_surfacing_recall", "abstention_correctness_unitless",
            "abstention_correctness_dimensions")
    HEADING = "## Every current gating metric"

    def test_it_lists_every_gating_metric_with_its_exact_limit(self):
        listed = {row[0]: (row[2].split()[0], float(row[2].split()[1]))
                  for row in _table_rows(EVALS, self.HEADING)}
        expected = _gating_limits()
        self.assertEqual(set(listed), set(expected),
                         "the gating table and the harness disagree on WHICH "
                         "metrics gate")
        for name, (kind, limit) in expected.items():
            self.assertEqual(listed[name], (kind, limit),
                             f"{name} is a {kind} of {limit} in the harness")

    def test_the_gating_count_it_claims_is_the_real_count(self):
        count = len(_gating_limits())
        words = {12: "Twelve", 13: "Thirteen", 14: "Fourteen", 15: "Fifteen",
                 16: "Sixteen"}
        self.assertIn(f"{words[count]} metrics gate", EVALS,
                      f"{count} metrics gate; the doc says otherwise")

    def test_the_limits_are_written_to_two_decimals(self):
        """0.9 and 0.90 are the same floor and only one of them survives a
        diff against the harness. The doc picks one."""
        for row in _table_rows(EVALS, self.HEADING):
            value = row[2].split()[1]
            self.assertRegex(value, r"^\d\.\d\d$", row[0])

    def test_the_lifecycle_table_matches_the_floors_the_gaps_were_promoted_to(self):
        rows = {row[0]: row for row in
                _table_rows(EVALS, "## The red-metric lifecycle, all three gaps")}
        self.assertEqual(set(rows), set(self.GAPS),
                         "the lifecycle table is not the three known gaps")
        limits = _gating_limits()
        for name in self.GAPS:
            kind, limit = limits[name]
            self.assertEqual(kind, "floor", name)
            self.assertEqual(rows[name][5], f"floor {limit:.2f}",
                             f"{name} was promoted to a different floor")

    def test_every_gap_it_lists_was_frozen_at_the_baseline_it_quotes(self):
        """All three baselines are 0.00, and each spec of record says so. The
        harness no longer carries them because all three are closed, which is
        exactly why the number needs a home that is checked."""
        rows = {row[0]: row for row in
                _table_rows(EVALS, "## The red-metric lifecycle, all three gaps")}
        for name in self.GAPS:
            self.assertEqual(rows[name][2], "0.00", f"{name} baseline")
        v2_spec = (ROOT / "docs" / "eval_v2_spec.md").read_text()
        self.assertIn("baseline 0.0", v2_spec)
        self.assertIn("Frozen at 0.00", V3_SPEC)

    def test_it_does_not_claim_an_open_gap(self):
        self.assertEqual(eh.KNOWN_GAP_BASELINES, {})
        self.assertIn("is empty today", EVALS)
        self.assertIn("All three are\nclosed", EVALS)

    def test_the_two_noise_numbers_are_named_and_neither_gates(self):
        gating = _gating_limits()
        for metric in ("false_flag_rate", "unit_assumption_flag_rate"):
            self.assertNotIn(metric, gating,
                             f"{metric} now gates; the noise section is stale")
        v1 = eh.score.__doc__ and True
        self.assertTrue(v1)
        self.assertIn("FALSE FLAG RATE (BOUNDARY)", EVALS)
        self.assertIn("UNIT-ASSUMPTION FLAG RATE", EVALS)

    def test_the_unfrozen_traps_are_still_unfrozen(self):
        """The doc promises two traps do not exist yet. If one gets frozen,
        this is where the promise gets updated."""
        self.assertFalse((ROOT / "eval" / "v4").exists(),
                         "v4 exists; the templated-traps section is stale")
        key_columns = set(pd.read_csv(ROOT / "eval" / "v2" / "answer_key.csv").columns)
        self.assertNotIn("case_weight_lb", key_columns)
        source = (ROOT / "extractor.py").read_text()
        self.assertIn("raise NotImplementedError", source,
                      "the LLM fallback ships a mapping and the trap is not "
                      "frozen")

    def test_it_links_all_three_set_specs(self):
        for target in ("eval_v1_spec.md", "eval_v2_spec.md", "eval_v3_spec.md"):
            self.assertIn(f"]({target})", EVALS, f"EVALS.md does not link {target}")
            self.assertTrue((ROOT / "docs" / target).exists(), target)


class V3SpecMatchesTheFrozenFilesTest(unittest.TestCase):
    """It documents what IS. If the two disagree, the files are right."""

    @classmethod
    def setUpClass(cls):
        cls.key = pd.read_csv(ROOT / "eval" / "v3" / "answer_key.csv")

    def test_every_frozen_case_appears_with_its_exact_dimensions(self):
        for _, row in self.key.iterrows():
            dims = row["dims_shown"].replace("x", " x ")
            self.assertIn(f"| {row['sku_id']} | {dims} |", V3_SPEC,
                          f"{row['sku_id']} missing or wrong in the spec")

    def test_the_tiers_it_claims_match_the_answer_key(self):
        for _, row in self.key.iterrows():
            if row["family"] not in ("d", "e"):
                continue
            line = [l for l in V3_SPEC.split("\n")
                    if l.startswith(f"| {row['sku_id']} |")][0]
            self.assertIn(row["tier_as_inches"], line, row["sku_id"])
            self.assertIn(row["tier_as_metric"], line, row["sku_id"])

    def test_the_spec_documents_no_case_that_is_not_frozen(self):
        """The discarded 25x12x8 may be discussed, but never listed as if it
        were part of the set."""
        case_list = V3_SPEC.split("## Trap purity")[0]
        self.assertNotIn("25.0 x 12.0 x 8.0", case_list)
        self.assertIn("25 inches is 4.2 percent over", V3_SPEC,
                      "the reason it was discarded must survive somewhere")

    def test_it_states_every_pinned_reading_label(self):
        labels = units.candidate_tiers(
            {"unit_weight_lb": 10.0, "unit_length_in": 20.0,
             "unit_width_in": 10.0, "unit_height_in": 6.0}, units.DIM_FIELDS)
        for label in labels:
            self.assertIn(label, V3_SPEC, f"spec omits reading label {label}")

    def test_the_floors_it_quotes_match_the_harness(self):
        self.assertEqual(eh.FLOORS_V3["classify_accuracy_dimensions"], 0.95)
        self.assertEqual(eh.FLOORS_V3["abstention_correctness_dimensions"], 0.95)
        self.assertEqual(eh.CEILINGS_V3["false_abstention_dimensions"], 0.05)
        for quoted in ("floor 0.95", "ceiling 0.05"):
            self.assertIn(quoted, V3_SPEC)

    def test_it_does_not_claim_an_open_known_gap(self):
        self.assertEqual(eh.KNOWN_GAP_BASELINES, {})
        self.assertIn("no gap remains open", V3_SPEC)


class ReadmeTest(unittest.TestCase):
    def test_the_pasted_invariant_count_matches_the_real_suite(self):
        """The line that actually went stale. Counted without running the
        suite, so this does not recurse into the harness."""
        loader = unittest.TestLoader()
        discovered = loader.discover(str(ROOT), pattern="test_*.py")
        actual = discovered.countTestCases()
        claimed = re.search(r"invariant tests passing:\s+(\d+)/(\d+)", README)
        self.assertIsNotNone(claimed, "README no longer shows the test count")
        self.assertEqual(int(claimed.group(2)), actual,
                         f"README says {claimed.group(2)} invariant tests, the "
                         f"suite has {actual}")

    def test_every_linked_doc_exists(self):
        for target in re.findall(r"\]\((docs/[^)]+)\)", README):
            self.assertTrue((ROOT / target).exists(), f"dead link: {target}")

    def test_every_doc_is_linked(self):
        """A doc nobody links to is a doc nobody reads."""
        linked = set(re.findall(r"\]\((docs/[^)]+)\)", README))
        on_disk = {f"docs/{p.name}" for p in (ROOT / "docs").glob("*.md")}
        self.assertEqual(on_disk - linked, set(),
                         "these docs exist but the README links none of them")


class DemoBannerTest(unittest.TestCase):
    def test_the_banner_counts_the_frozen_sets_correctly(self):
        """It said "two" after v3 was frozen. It is the first thing a visitor
        reads, and it undercounted the evidence it exists to point at."""
        manifests = [ROOT / "eval" / "FROZEN_MANIFEST.json"]
        manifests += sorted((ROOT / "eval").glob("*/FROZEN_MANIFEST.json"))
        count = len([m for m in manifests if m.exists()])
        words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}

        seen = []

        class FakeSt:
            def warning(self, text, *a, **k):
                seen.append(text)

            def caption(self, *a, **k):
                pass

        import os
        previous = os.environ.get(demo.DEMO_ENV)
        os.environ[demo.DEMO_ENV] = "1"
        try:
            demo.banner(FakeSt())
        finally:
            if previous is None:
                os.environ.pop(demo.DEMO_ENV, None)
            else:
                os.environ[demo.DEMO_ENV] = previous

        self.assertEqual(len(seen), 1)
        self.assertIn(f"{words[count]} frozen", seen[0].lower(),
                      f"{count} frozen sets exist; the banner says otherwise")


if __name__ == "__main__":
    unittest.main(verbosity=2)
