from __future__ import annotations

import unittest

import budget_resume_journey as br


class BudgetResumeVerdictTests(unittest.TestCase):
    def verdict(self, **overrides):
        args = dict(kill_pass=True, provider_requests=4, cap=4,
                    resumed_timed_out=False, bad_request=False)
        args.update(overrides)
        return br.budget_resume_verdict(**args)

    def test_within_the_cap_passes(self) -> None:
        self.assertTrue(self.verdict()["pass"])

    def test_a_reset_budget_is_caught(self) -> None:
        self.assertEqual(self.verdict(provider_requests=7)["reason"],
                         "budget_was_reset_by_the_resume")

    def test_a_first_run_that_was_not_killed_as_planned_is_not_a_pass(self) -> None:
        self.assertEqual(self.verdict(kill_pass=False)["reason"],
                         "first_run_not_killed_as_planned")

    def test_a_timed_out_resume_or_bad_request_fails(self) -> None:
        self.assertFalse(self.verdict(resumed_timed_out=True)["pass"])
        self.assertFalse(self.verdict(bad_request=True)["pass"])

    def test_a_resume_that_never_called_the_provider_is_not_a_pass(self) -> None:
        self.assertEqual(self.verdict(resume_requests=0)["reason"],
                         "resumed_run_never_called_the_provider")

    def test_too_few_requests_means_the_premise_failed(self) -> None:
        self.assertEqual(self.verdict(provider_requests=1)["reason"],
                         "premise_failed_too_few_requests")


class ConcurrentResumeVerdictTests(unittest.TestCase):
    def verdict(self, **overrides):
        args = dict(exit_codes=(0, 1), timed_out=False, group_clean=True,
                    provider_requests=4, counts={"echo": 3}, planned_calls=3,
                    bad_request=False)
        args.update(overrides)
        return br.concurrent_resume_verdict(**args)

    def test_one_worker_and_one_refusal_passes(self) -> None:
        self.assertTrue(self.verdict()["pass"])
        self.assertTrue(self.verdict(exit_codes=(1, 0))["pass"])

    def test_two_successes_or_two_failures_fail(self) -> None:
        self.assertEqual(self.verdict(exit_codes=(0, 0))["reason"],
                         "not_exactly_one_resumer_succeeded")
        self.assertEqual(self.verdict(exit_codes=(1, 1))["reason"],
                         "not_exactly_one_resumer_succeeded")

    def test_a_second_resumer_that_reached_the_provider_fails(self) -> None:
        self.assertEqual(self.verdict(provider_requests=8)["reason"],
                         "second_resumer_reached_the_provider")

    def test_a_repeated_or_lost_call_fails(self) -> None:
        self.assertEqual(self.verdict(counts={"echo": 6})["reason"],
                         "a_call_was_dispatched_twice_or_lost")
        self.assertEqual(self.verdict(counts={"echo": 2, "other": 2})["reason"],
                         "a_call_was_dispatched_twice_or_lost")
        self.assertEqual(self.verdict(counts={"echo": 2})["reason"],
                         "a_call_was_dispatched_twice_or_lost")

    def test_a_timeout_dirty_group_or_bad_request_fails(self) -> None:
        self.assertFalse(self.verdict(timed_out=True)["pass"])
        self.assertFalse(self.verdict(exit_codes=(0, None))["pass"])
        self.assertFalse(self.verdict(group_clean=False)["pass"])
        self.assertFalse(self.verdict(bad_request=True)["pass"])


if __name__ == "__main__":
    unittest.main()
