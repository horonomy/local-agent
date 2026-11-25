from __future__ import annotations

import os
import unittest

import background_orphans_journey as bo


def verdict(**overrides):
    args = dict(
        variant="sigkill", seen_alive=True, survivors=[], rows=[("lost", 123)],
        owner_pid=123, enumeration_failed=False, bad_request=False,
    )
    args.update(overrides)
    return bo.background_orphans_verdict(**args)


class VerdictTests(unittest.TestCase):
    def test_gone_work_and_settled_rows_pass(self) -> None:
        self.assertTrue(verdict()["pass"])
        self.assertTrue(verdict(rows=[("completed", 123), ("cancelled", 123)])["pass"])

    def test_a_surviving_process_fails(self) -> None:
        self.assertEqual(verdict(survivors=[999])["reason"], "background_work_outlived_its_parent")

    def test_a_running_row_for_the_dead_owner_fails(self) -> None:
        self.assertEqual(verdict(rows=[("running", 123)])["reason"], "task_record_left_running")

    def test_a_running_row_for_a_live_unrelated_owner_is_not_ours(self) -> None:
        # This test process is alive and is not the agent (owner_pid 123).
        self.assertTrue(verdict(rows=[("running", os.getpid())])["pass"])

    def test_premises_that_did_not_hold_fail_closed(self) -> None:
        self.assertEqual(verdict(seen_alive=False)["reason"],
                         "premise_failed_worker_sleep_never_started")
        self.assertEqual(verdict(rows=[])["reason"],
                         "premise_failed_no_task_record_was_written")
        self.assertEqual(verdict(rows=None)["reason"], "task_store_unreadable")
        self.assertEqual(verdict(survivors=None)["reason"], "process_enumeration_failed")
        self.assertEqual(verdict(enumeration_failed=True)["reason"],
                         "process_enumeration_failed")
        self.assertFalse(verdict(bad_request=True)["pass"])


class HelperTests(unittest.TestCase):
    def test_pid_alive(self) -> None:
        self.assertTrue(bo.pid_alive(os.getpid()))
        self.assertFalse(bo.pid_alive(2**22 + 12345))

    def test_the_config_allows_delegation_and_only_sleep(self) -> None:
        from pathlib import Path

        text = bo.render_config(Path("/tmp/x"), 1234)
        self.assertIn('mode = "allow"', text)
        self.assertIn('allowed_commands = ["sleep", "sh"]', text)
        self.assertIn('agent = "worker"', text)


if __name__ == "__main__":
    unittest.main()
