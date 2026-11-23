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


class PassPredicateTests(unittest.TestCase):
    READY = "ready pid=1 frame=1,2,3,4"

    def leg(self, name: str, **over: object) -> bool:
        args: dict[str, object] = dict(
            final_state=f"clicks=1 text={smoke.TYPED}" if name == "approved" else self.READY,
            initial_state=self.READY,
            provider_requests=5,
            approvals=4,
            local_png=True,
            leaked=False,
            timed_out=False,
            permission_missing=False,
        )
        args.update(over)
        return smoke.leg_passes(name, **args)  # type: ignore[arg-type]

    def test_real_runs_pass(self) -> None:
        self.assertTrue(self.leg("approved"))
        self.assertTrue(self.leg("unlisted"))

    def test_unlisted_leg_that_never_exercised_the_tool_does_not_pass(self) -> None:
        self.assertFalse(self.leg("unlisted", provider_requests=0, approvals=0))
        self.assertFalse(self.leg("unlisted", provider_requests=1))
        self.assertFalse(self.leg("unlisted", approvals=0))

    def test_unlisted_leg_with_any_fixture_change_does_not_pass(self) -> None:
        self.assertFalse(self.leg("unlisted", final_state="clicks=0 text=hello-"))
        self.assertFalse(self.leg("unlisted", final_state="clicks=1 text="))

    def test_timeout_permission_leak_and_missing_png_fail_closed(self) -> None:
        for leg in ("approved", "unlisted"):
            self.assertFalse(self.leg(leg, timed_out=True))
            self.assertFalse(self.leg(leg, permission_missing=True))
            self.assertFalse(self.leg(leg, leaked=True))
        self.assertFalse(self.leg("approved", local_png=False))
        self.assertFalse(self.leg("approved", final_state="clicks=1 text="))


class HardExitTests(unittest.TestCase):
    def test_exec_failure_in_the_child_cannot_fall_through_into_the_harness(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bad = root / "not-a-binary"
            bad.write_bytes(b"\x00\x01 not an executable format")
            bad.chmod(bad.stat().st_mode | stat.S_IXUSR)
            err = io.StringIO()
            started = time.monotonic()
            with contextlib.redirect_stderr(err):
                run = smoke.drive(bad, root, deadline=5.0)
            self.assertLess(time.monotonic() - started, 5.0 + smoke.REAP_SECONDS)
        self.assertEqual(run["approvals"], 0)
        self.assertRegex(err.getvalue(), r"child (reaped|exited)")
        self.assertNotIn("deadline", err.getvalue())

    def test_watchdog_kills_spawned_processes_removes_dirs_and_exits_3(self) -> None:
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as d:
            private = Path(d) / "private"
            private.mkdir()
            (private / "shot.png").write_bytes(b"x")
            pidfile = Path(d) / "pid"
            code = (
                "import os, subprocess, time, pathlib, desktop_smoke as s;"
                f"p=subprocess.Popen(['sleep','300']); pathlib.Path({str(pidfile)!r}).write_text(str(p.pid));"
                f"s._PIDS.add(p.pid); s._DIRS.append(pathlib.Path({str(private)!r}));"
                "s.install_watchdog(1, 'v-test'); time.sleep(30)"
            )
            started = time.monotonic()
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=Path(__file__).parent,
                capture_output=True,
                text=True,
                timeout=20,
            )
            elapsed = time.monotonic() - started
            child = int(pidfile.read_text())
            time.sleep(0.3)
            try:
                os.kill(child, 0)
                alive = True
            except ProcessLookupError:
                alive = False
            if alive:
                os.kill(child, 9)
            gone = not private.exists()
        self.assertEqual(proc.returncode, 3)
        self.assertLess(elapsed, 10.0)
        self.assertIn("watchdog_timeout", proc.stdout)
        self.assertIn("global watchdog expired", proc.stderr)
        self.assertFalse(alive)
        self.assertTrue(gone)


if __name__ == "__main__":
    unittest.main()
