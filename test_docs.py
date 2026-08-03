"""Documentation integrity.

Every check here exists because the thing it checks drifted. The README's
pasted gate output went stale by one line, and the demo banner undercounted
the frozen eval sets, because nothing compared prose to reality. Prose that
claims a number is a claim, and claims are testable.

docs/eval_v3_spec.md is a RETROSPECTIVE spec: written after the freeze from
the frozen files. Its whole value rests on not contradicting them, so that is
asserted rather than trusted.
"""
import pathlib
import re
import unittest

import pandas as pd

import demo
import eval_harness as eh
import units

ROOT = pathlib.Path(__file__).parent
README = (ROOT / "README.md").read_text()
V3_SPEC = (ROOT / "docs" / "eval_v3_spec.md").read_text()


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
