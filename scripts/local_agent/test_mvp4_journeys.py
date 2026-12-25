from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import mvp4_journeys as cat

REPO = Path(__file__).resolve().parents[2]


class CatalogueTests(unittest.TestCase):
    """Catalogue consistency only; no journey is executed here."""

    def test_repo_catalogue_resolves_every_cited_rust_test(self) -> None:
        self.assertEqual(cat.find_problems(REPO), [])

    def test_required_coverage_is_present(self) -> None:
        ids = {j.id for j in cat.JOURNEYS}
        self.assertTrue({f"MVP4-H{n}" for n in range(1, 10)} <= ids)
        self.assertTrue(
            any(j.classification == cat.DEFINED_NOT_RUN for j in cat.JOURNEYS)
        )

    def test_report_never_claims_a_pass(self) -> None:
        out = cat.report()
        self.assertEqual(out["executed"], [])
        for item in out["journeys"]:
            self.assertNotIn("pass", item["status"].lower())

    def test_local_desktop_only_tests_declare_the_ci_gap(self) -> None:
        for journey in cat.JOURNEYS:
            if any(t.path == cat.COMPUTER for t in journey.rust_tests):
                self.assertIn("--features local-desktop", journey.ci_gap)
                self.assertIn("no CI job", journey.ci_gap)

    def test_missing_citation_is_detected(self) -> None:
        directory = tempfile.mkdtemp(prefix="local-agent-journeys-")
        self.assertTrue(cat.find_problems(Path(directory)))

    def test_defined_not_run_needs_owner_action_and_no_tests(self) -> None:
        base = next(j for j in cat.JOURNEYS if j.classification == cat.DEFINED_NOT_RUN)
        bad = replace(base, owner_action="", rust_tests=cat.JOURNEYS[0].rust_tests)
        problems = cat.find_problems(REPO, (bad,))
        self.assertTrue(any("owner_action" in p for p in problems))
        self.assertTrue(any("cites no tests" in p for p in problems))

    def test_hermetic_without_test_and_duplicate_ids_are_detected(self) -> None:
        first = cat.JOURNEYS[0]
        bare = replace(first, rust_tests=())
        problems = cat.find_problems(REPO, (bare, bare))
        self.assertTrue(any("cites no test" in p for p in problems))
        self.assertTrue(any("duplicate" in p for p in problems))

    def test_unknown_classification_is_detected(self) -> None:
        bad = replace(cat.JOURNEYS[0], classification="PASSED")
        self.assertTrue(
            any("classification" in p for p in cat.find_problems(REPO, (bad,)))
        )


if __name__ == "__main__":
    unittest.main()
