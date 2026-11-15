"""Sibling imports must work under `python3 -I`, which drops the script directory from sys.path."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run_isolated(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", *args],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=HERE.parent,
    )


class IsolatedImportTests(unittest.TestCase):
    def test_egress_probe_imports_its_sibling_under_isolated_mode(self) -> None:
        result = run_isolated(str(HERE / "egress_probe.py"), "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)

    def test_golden_journey_reaches_its_governance_import_under_isolated_mode(self) -> None:
        # `true` is an executable that is not the agent, so the case fails quickly, but only
        # after run_case has imported the governance sibling module.
        true = shutil.which("true")
        if true is None:
            self.skipTest("no `true` executable on PATH")
        result = run_isolated(
            str(HERE / "golden_journey.py"),
            "--binary",
            true,
            "--case",
            "policy_deny",
            "--deadline",
            "5",
        )
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertNotIn("No module named", result.stderr)


if __name__ == "__main__":
    unittest.main()
