from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import mvp5_journeys as cat

REPO = Path(__file__).resolve().parents[2]


class CatalogueTests(unittest.TestCase):
    """Catalogue consistency only; no journey is executed here."""

    def test_repo_catalogue_resolves_every_citation(self) -> None:
        self.assertEqual(cat.find_problems(REPO), [])

    def test_required_rows_are_present(self) -> None:
        ids = {j.id for j in cat.JOURNEYS}
        self.assertTrue({f"MVP5-H{n}" for n in range(1, 13)} <= ids)
        self.assertTrue({"MVP5-G1", "MVP5-B1"} <= ids)

    def test_cumulative_golden_row_lists_four_zero_plus_the_new_cases(self) -> None:
        row = next(j for j in cat.JOURNEYS if j.id == "MVP5-G1")
        self.assertEqual(len(cat.FOUR_ZERO_GOLDEN), 9)
        self.assertEqual(len(cat.FIVE_ZERO_GOLDEN), 12)
        self.assertEqual(
            set(row.golden_cases), set(cat.FOUR_ZERO_GOLDEN) | set(cat.FIVE_ZERO_GOLDEN)
        )

    def test_every_new_golden_case_is_cited_by_some_row(self) -> None:
        cited = {case for j in cat.JOURNEYS for case in j.golden_cases}
        self.assertTrue(set(cat.FIVE_ZERO_GOLDEN) <= cited)

    def test_open_items_are_recorded_not_verified_or_deferred(self) -> None:
        open_rows = [j for j in cat.JOURNEYS if j.classification != cat.HERMETIC]
        self.assertTrue(open_rows)
        for row in open_rows:
            self.assertTrue(row.owner_action)
            self.assertFalse(row.rust_tests or row.golden_cases or row.scripts)

    def test_report_never_claims_a_pass(self) -> None:
        out = cat.report()
        self.assertEqual(out["executed"], [])
        for item in out["journeys"]:
            self.assertNotIn("pass", item["status"].lower())

    def test_missing_citation_is_detected(self) -> None:
        directory = tempfile.mkdtemp(prefix="local-agent-journeys-")
        self.assertTrue(cat.find_problems(Path(directory)))

    def test_unregistered_golden_case_and_missing_script_are_detected(self) -> None:
        base = next(j for j in cat.JOURNEYS if j.id == "MVP5-H7")
        bad = replace(base, golden_cases=("no_such_case",), scripts=("scripts/nope.py",))
        problems = cat.find_problems(REPO, (bad,))
        self.assertTrue(any("no_such_case" in p for p in problems))
        self.assertTrue(any("nope.py" in p for p in problems))

    def test_hermetic_without_citation_and_open_with_citation_are_detected(self) -> None:
        hermetic = next(j for j in cat.JOURNEYS if j.id == "MVP5-H7")
        open_row = next(j for j in cat.JOURNEYS if j.id == "MVP5-N4")
        problems = cat.find_problems(
            REPO,
            (
                replace(hermetic, golden_cases=()),
                replace(open_row, owner_action="", golden_cases=("crash_resume",)),
            ),
        )
        self.assertTrue(any("cites nothing" in p for p in problems))
        self.assertTrue(any("owner_action" in p for p in problems))
        self.assertTrue(any("cites no evidence" in p for p in problems))

    def test_duplicate_ids_and_unknown_classification_are_detected(self) -> None:
        first = cat.JOURNEYS[0]
        problems = cat.find_problems(
            REPO, (first, first, replace(first, id="X", classification="MAYBE"))
        )
        self.assertTrue(any("duplicate id" in p for p in problems))
        self.assertTrue(any("unknown classification" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
