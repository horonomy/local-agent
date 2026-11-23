"""Harness tests for desktop_smoke.py: a stuck agent or stuck cleanup must end
the run inside its deadline and say where it was.

No display, fixture app or packaged binary is needed; the agent is a stub.
"""

from __future__ import annotations

import contextlib
import io
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

import desktop_smoke as smoke


def stub_agent(directory: Path, body: str) -> Path:
    path = directory / "stub-agent"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class HarnessDeadlineTests(unittest.TestCase):
    def test_silent_agent_times_out_within_the_deadline_and_reports_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            agent = stub_agent(root, "trap '' TERM; sleep 300")
            err = io.StringIO()
            started = time.monotonic()
            with contextlib.redirect_stderr(err):
                run = smoke.drive(agent, root, deadline=2.0)
            elapsed = time.monotonic() - started
        self.assertTrue(run["timed_out"])
        self.assertEqual(run["approvals"], 0)
        self.assertLess(elapsed, 2.0 + smoke.REAP_SECONDS + 3.0)
        log = err.getvalue()
        self.assertIn("deadline 2s reached", log)
        self.assertIn("output_bytes=0", log)
        self.assertRegex(log, r"child (reaped|already_reaped)")

    def test_child_that_cannot_be_collected_does_not_block_cleanup(self) -> None:
        pid = os.fork()
        if pid == 0:
            time.sleep(60)
            os._exit(0)
        original = smoke.REAP_SECONDS
        smoke.REAP_SECONDS = 0.5
        try:
            started = time.monotonic()
            outcome = smoke.reap(pid)
            elapsed = time.monotonic() - started
        finally:
            smoke.REAP_SECONDS = original
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        self.assertEqual(outcome, "unreapable")
        self.assertLess(elapsed, 2.0)

    def test_progress_log_never_contains_typed_text(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            smoke.log("prompt sent")
        self.assertNotIn(smoke.TYPED, err.getvalue())
        self.assertRegex(err.getvalue(), r"^\[smoke \+\s*\d+\.\ds\] prompt sent\n$")


if __name__ == "__main__":
    unittest.main()
