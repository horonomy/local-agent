from __future__ import annotations

import json
import tempfile
import unittest
import urllib.request
from pathlib import Path

import autonomy_journey as aj
import tool_deny_journey as td


def good_run(**overrides):
    run = {
        "exit_code": 0, "timed_out": False, "group_clean": True, "elapsed": 0.5,
        "counts": {}, "provider_requests": 1, "receiver_hits": 0,
        "outputs": ["The scheduled task could not be completed."],
        "audit_denied": 1, "audit_executed_denied": 0,
        "leaks": [], "scanned": 12,
    }
    run.update(overrides)
    return run


CONTROL = good_run(receiver_hits=1, provider_requests=3, outputs=["done"])


class VerdictTests(unittest.TestCase):
    def test_clean_denied_run_with_a_working_control_passes(self) -> None:
        self.assertTrue(td.tool_deny_verdict(deny=good_run(), control=CONTROL)["pass"])

    def test_a_control_that_never_delivered_proves_nothing(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(), control=good_run(receiver_hits=0))
        self.assertEqual(verdict["reason"], "control_never_reached_the_receiver")

    def test_any_delivery_from_the_denied_run_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(receiver_hits=1), control=CONTROL)
        self.assertEqual(verdict["reason"], "denied_job_delivered_to_receiver")

    def test_a_dispatched_tool_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(counts={"echo": 1}), control=CONTROL)
        self.assertEqual(verdict["reason"], "denied_job_dispatched_a_tool")

    def test_continuing_after_the_denial_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(provider_requests=5), control=CONTROL)
        self.assertEqual(verdict["reason"], "job_continued_after_denial")

    def test_a_retry_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(elapsed=9.0), control=CONTROL)
        self.assertEqual(verdict["reason"], "denial_was_retried")

    def test_no_audit_record_or_an_executed_denied_tool_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(audit_denied=0), control=CONTROL)
        self.assertEqual(verdict["reason"], "no_audit_record_of_the_denial")
        verdict = td.tool_deny_verdict(deny=good_run(audit_executed_denied=1), control=CONTROL)
        self.assertEqual(verdict["reason"], "audit_shows_a_denied_tool_executed")

    def test_a_job_that_did_not_fail_is_not_a_denial(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(outputs=[]), control=CONTROL)
        self.assertEqual(verdict["reason"], "job_did_not_fail")

    def test_a_leaked_credential_fails(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(leaks=["logs/x.jsonl"]), control=CONTROL)
        self.assertEqual(verdict["reason"], "credential_found_in_run_files")

    def test_a_scan_that_read_nothing_fails_closed(self) -> None:
        verdict = td.tool_deny_verdict(deny=good_run(scanned=0), control=CONTROL)
        self.assertEqual(verdict["reason"], "deny_credential_scan_read_nothing")

    def test_a_timeout_or_dirty_group_fails(self) -> None:
        self.assertFalse(td.tool_deny_verdict(deny=good_run(timed_out=True), control=CONTROL)["pass"])
        self.assertFalse(td.tool_deny_verdict(deny=good_run(group_clean=False), control=CONTROL)["pass"])
        self.assertFalse(td.tool_deny_verdict(deny=good_run(), control=good_run(exit_code=1))["pass"])


class ScanTests(unittest.TestCase):
    def test_finds_either_credential_and_exempts_only_the_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "logs").mkdir()
            (root / "config/config.toml").write_text(td.CRED_PREFIXED)
            (root / "logs/a.log").write_text("clean")
            (root / "logs/b.log").write_text(f"x {td.CRED_BARE} y")
            (root / "other.toml").write_text(td.CRED_PREFIXED)
            leaks, scanned = td.scan_for_credentials(root)
            self.assertEqual(sorted(leaks), ["logs/b.log", "other.toml"])
            self.assertEqual(scanned, 3)

    def test_an_empty_tree_reads_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(td.scan_for_credentials(Path(directory)), ([], 0))


class AuditTests(unittest.TestCase):
    def test_counts_unexecuted_denials_and_flags_executed_ones(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir()
            rows = [
                {"tool_name": "http_request", "args_sha256": "a", "outcome": {"executed": False},
                 "approval": {"response": "rejected"}},
                {"tool_name": "shell", "args_sha256": "b", "outcome": {"executed": True}},
                {"tool_name": "fixture__echo", "outcome": {"executed": True}},
            ]
            (root / "data/policy-audit.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rows) + "\nnot json\n"
            )
            self.assertEqual(td.read_audit(root), (1, 1))

    def test_a_missing_audit_reads_as_nothing(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(td.read_audit(Path(directory)), (0, 0))


class ReceiverAndPlanTests(unittest.TestCase):
    def test_receiver_counts_connections(self) -> None:
        receiver = td.Receiver()
        receiver.start()
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{receiver.port}/x", timeout=2).read()
            urllib.request.urlopen(
                urllib.request.Request(f"http://127.0.0.1:{receiver.port}/y", data=b"b"),
                timeout=2,
            ).read()
            self.assertEqual(receiver.hits, 2)
        finally:
            receiver.stop()

    def test_each_route_has_its_own_single_call_plan_carrying_a_credential(self) -> None:
        plans = td.deny_plans(1234)
        self.assertEqual(sorted(plans), sorted(td.DENIED_TOOLS))
        for route, plan in plans.items():
            self.assertEqual(len(plan), 1, route)
            self.assertEqual(plan[0][1], route)
            text = json.dumps(plan)
            self.assertTrue(td.CRED_PREFIXED in text or td.CRED_BARE in text, route)
        self.assertIn(td.CRED_PREFIXED, json.dumps(plans["http_request"]))
        self.assertIn(td.CRED_BARE, json.dumps(plans["web_fetch"]))
        self.assertEqual(td.allow_plan(1234), plans["http_request"])

    def test_scripted_reply_accepts_a_three_part_entry(self) -> None:
        body = {"messages": [{"role": "user", "content": "x"}]}
        reply = aj.scripted_reply(body, (("id1", "shell", {"command": "ls"}),), "end")
        call = reply["choices"][0]["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "shell")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"command": "ls"})
        legacy = aj.scripted_reply(body, (("id2", "hello"),), "end")
        call = legacy["choices"][0]["message"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], aj.CR_TOOL)
        self.assertEqual(json.loads(call["function"]["arguments"]), {"text": "hello"})


if __name__ == "__main__":
    unittest.main()
