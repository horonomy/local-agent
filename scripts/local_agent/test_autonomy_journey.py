from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import autonomy_journey as aj
import golden_journey as runner

FIXTURE = Path(__file__).with_name("mcp_fixture.py")

# Stub "binary": spawns the counting fixture as a grandchild and sends `calls`
# echo dispatches `gap` seconds apart, then exits (or hangs when asked).
DRIVER = r"""
import json, subprocess, sys, time
launcher, fixture, count, calls, gap, hang = sys.argv[1:7]
child = subprocess.Popen([sys.executable, "-c", launcher, fixture, count],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
for i in range(int(calls)):
    req = {"jsonrpc": "2.0", "id": i + 1, "method": "tools/call",
           "params": {"name": "echo", "arguments": {"text": "x"}}}
    child.stdin.write((json.dumps(req) + "\n").encode()); child.stdin.flush()
    time.sleep(float(gap))
if hang == "1":
    time.sleep(60)
child.stdin.close(); child.wait(timeout=5)
"""


class AutonomyHarnessTests(unittest.TestCase):
    """Synthetic harness checks with a stub child, not product-binary evidence."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="local-agent-aj-")
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)
        self.count = self.root / "count.log"
        self.driver = self.root / "driver.py"
        self.driver.write_text(DRIVER)

    def argv(self, calls: int, gap: float = 0.15, hang: bool = False) -> list[str]:
        return [
            sys.executable,
            str(self.driver),
            aj.COUNTING_LAUNCHER,
            str(FIXTURE),
            str(self.count),
            str(calls),
            str(gap),
            "1" if hang else "0",
        ]

    def test_counter_records_name_and_id_and_survives_sigkill(self) -> None:
        result = aj.kill_after_nth_dispatch(self.argv(5, hang=True), self.count, 2, 10)
        self.assertTrue(result.observed)
        self.assertEqual(aj.read_counts(self.count), {"echo": result.counts.get("echo", -1)})
        self.assertEqual(aj.read_counts_by_call_id(self.count).get("1"), 1)

    def test_kill_stops_at_nth_dispatch_and_leaves_no_group_member(self) -> None:
        result = aj.kill_after_nth_dispatch(self.argv(6, gap=0.4), self.count, 3, 10)
        self.assertTrue(result.observed and result.killed)
        self.assertTrue(result.group_clean)
        # Poll-driven kill: >= nth, overshoot bounded to one extra dispatch.
        self.assertGreaterEqual(result.counts.get("echo", 0), 3)
        self.assertLessEqual(result.counts.get("echo", 0), 4)
        final = dict(result.counts)
        time.sleep(0.9)  # a survivor would have dispatched more by now
        self.assertEqual(aj.read_counts(self.count), final)
        self.assertTrue(aj.kill_verdict(result, 3)["pass"])

    def test_group_is_empty_after_kill(self) -> None:
        proc_argv = self.argv(3, hang=True)
        result = aj.kill_after_nth_dispatch(proc_argv, self.count, 1, 10)
        self.assertTrue(result.group_clean)

    def test_resume_reads_preserved_count_and_reports_exit_code(self) -> None:
        killed = aj.kill_after_nth_dispatch(self.argv(6, gap=0.4), self.count, 2, 10)
        self.assertGreaterEqual(killed.counts.get("echo", 0), 2)
        kept = killed.counts["echo"]
        result = aj.resume(self.argv(2, gap=0.05), self.count, 10)
        self.assertEqual(result.preserved, {"echo": kept})
        self.assertEqual(result.counts, {"echo": kept + 2})
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(result.group_clean)
        self.assertTrue(aj.resume_verdict(result)["pass"])

    def test_preseeded_count_file_cannot_satisfy_kill(self) -> None:
        self.count.write_text("echo\t90\necho\t91\necho\t92\n")
        result = aj.kill_after_nth_dispatch(self.argv(1, hang=True), self.count, 2, 1.0)
        # Only one real dispatch happens, so baseline 3 + nth 2 is unreachable.
        self.assertFalse(result.observed)
        self.assertEqual(result.baseline, 3)
        self.assertFalse(aj.kill_verdict(result, 2)["pass"])

    def test_preseeded_count_file_requires_new_records(self) -> None:
        self.count.write_text("echo\t90\necho\t91\n")
        result = aj.kill_after_nth_dispatch(self.argv(5, gap=0.2, hang=True), self.count, 2, 10)
        self.assertTrue(result.observed)
        self.assertGreaterEqual(sum(result.counts.values()) - 2, 2)
        self.assertTrue(aj.kill_verdict(result, 2)["pass"])

    def test_kill_before_nth_dispatch_when_child_exits_early_is_not_observed(self) -> None:
        result = aj.kill_after_nth_dispatch(self.argv(1, gap=0.05), self.count, 3, 10)
        self.assertFalse(result.observed)
        self.assertTrue(result.exited_early)
        self.assertFalse(aj.kill_verdict(result, 3)["pass"])

    def test_kill_respects_deadline(self) -> None:
        start = time.monotonic()
        result = aj.kill_after_nth_dispatch(self.argv(1, hang=True), self.count, 5, 0.5)
        elapsed = time.monotonic() - start
        self.assertFalse(result.observed)
        self.assertFalse(result.killed)
        self.assertLess(elapsed, 0.5 + 4)
        self.assertTrue(result.group_clean)

    def test_resume_respects_deadline(self) -> None:
        start = time.monotonic()
        result = aj.resume(self.argv(1, hang=True), self.count, 0.5)
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.exit_code)
        self.assertLess(time.monotonic() - start, 0.5 + 4)
        self.assertTrue(result.group_clean)
        self.assertFalse(aj.resume_verdict(result)["pass"])

    def test_invalid_deadline_or_nth_does_no_work(self) -> None:
        for bad in (0, -1, float("nan"), float("inf")):
            self.assertFalse(aj.kill_after_nth_dispatch(self.argv(1), self.count, 1, bad).observed)
            self.assertIsNone(aj.resume(self.argv(1), self.count, bad).exit_code)
        self.assertFalse(aj.kill_after_nth_dispatch(self.argv(1), self.count, 0, 5).observed)
        self.assertFalse(self.count.exists())

    def test_resume_of_immediate_crash_fails_verdict(self) -> None:
        self.count.write_text("echo\t1\n")
        crash = [sys.executable, "-c", "import sys; sys.exit(1)"]
        result = aj.resume(crash, self.count, 10)
        self.assertEqual(result.exit_code, 1)
        self.assertFalse(aj.resume_verdict(result)["pass"])

    def test_torn_final_record_is_ignored(self) -> None:
        self.count.write_bytes(b"echo\t1\necho\t2\necho\t")
        self.assertEqual(aj.read_counts(self.count), {"echo": 2})
        self.assertEqual(aj.read_counts(self.root / "missing"), {})


class VerdictTests(unittest.TestCase):
    def test_call_count_verdict_fails_closed_without_observation(self) -> None:
        for expected in ({"echo": 1}, {"echo": 0}, {}):
            self.assertFalse(aj.call_count_verdict({}, expected)["pass"])
        self.assertEqual(aj.call_count_verdict({}, {"echo": 0})["reason"], "no_observation")

    def test_call_count_verdict_requires_exact_match(self) -> None:
        self.assertTrue(aj.call_count_verdict({"echo": 2}, {"echo": 2})["pass"])
        self.assertFalse(aj.call_count_verdict({"echo": 3}, {"echo": 2})["pass"])
        self.assertFalse(aj.call_count_verdict({"echo": 2, "fail": 1}, {"echo": 2})["pass"])
        self.assertTrue(aj.call_count_verdict({"echo": 2}, {"echo": 2, "fail": 0})["pass"])

    def test_kill_and_resume_verdicts_fail_closed(self) -> None:
        empty = aj.KillResult(False, False, False, True, {}, 0.0)
        self.assertFalse(aj.kill_verdict(empty, 1)["pass"])
        dirty = aj.KillResult(True, True, False, False, {"echo": 1}, 0.0)
        self.assertFalse(aj.kill_verdict(dirty, 1)["pass"])
        none_kept = aj.ResumeResult(0, False, True, {}, {"echo": 1}, 0.0)
        self.assertFalse(aj.resume_verdict(none_kept)["pass"])

    def test_resume_verdict_fails_closed(self) -> None:
        crashed = aj.ResumeResult(1, False, True, {"echo": 2}, {"echo": 3}, 0.0)
        self.assertEqual(aj.resume_verdict(crashed)["reason"], "unexpected_exit")
        self.assertTrue(aj.resume_verdict(crashed, expect_exit=1)["pass"])
        idle = aj.ResumeResult(0, False, True, {"echo": 2}, {"echo": 2}, 0.0)
        self.assertEqual(aj.resume_verdict(idle)["reason"], "too_few_new_dispatches")
        self.assertTrue(aj.resume_verdict(idle, min_new_dispatches=0)["pass"])
        progress = aj.ResumeResult(0, False, True, {"echo": 2}, {"echo": 3}, 0.0)
        self.assertTrue(aj.resume_verdict(progress)["pass"])

    def test_unnamed_record_is_not_a_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c"
            path.write_text("\t5\necho\t6\n")
            self.assertEqual(aj.read_counts(path), {"echo": 1})

    def test_run_autonomy_case_rejects_unknown_mode_and_deadline(self) -> None:
        out = aj.run_autonomy_case("nope", Path("x"), Path("y"), 5)
        self.assertEqual(out, {"case": "nope", "status": "invalid_input", "case_pass": False})

    def test_scripted_reply_replays_the_plan_then_finishes(self) -> None:
        plan = aj.CR_CALLS
        def tool_msgs(n: int) -> dict:
            return {"messages": [{"role": "user", "content": "x"}] + [{"role": "tool", "content": "r"}] * n}
        for n, (call_id, text) in enumerate(plan):
            reply = aj.scripted_reply(tool_msgs(n), plan, "END")["choices"][0]
            call = reply["message"]["tool_calls"][0]
            self.assertEqual(call["id"], call_id)
            self.assertEqual(json.loads(call["function"]["arguments"]), {"text": text})
            self.assertEqual(reply["finish_reason"], "tool_calls")
        done = aj.scripted_reply(tool_msgs(len(plan)), plan, "END")["choices"][0]
        self.assertEqual(done["message"]["content"], "END")
        self.assertEqual(done["finish_reason"], "stop")

    def test_ledger_notices_are_counted_in_tool_results_only(self) -> None:
        body = {"messages": [
            {"role": "user", "content": "already ran in an earlier attempt"},
            {"role": "tool", "content": "This call already ran in an earlier attempt of this run"},
            {"role": "tool", "content": "was started in an earlier attempt that stopped before it finished, so"},
            {"role": "tool", "content": "counted"},
        ]}
        self.assertEqual(aj.ledger_notices_in(body), 2)

    def test_crash_resume_verdict_fails_closed(self) -> None:
        kill = aj.KillResult(True, True, False, True, {"echo": 2}, 1.0, 0)
        resumed = aj.ResumeResult(0, False, True, {"echo": 2}, {"echo": 3}, 1.0)
        ok = aj.crash_resume_verdict(kill, resumed, 2, False, False)
        self.assertTrue(ok["pass"], ok)

        def verdict(**changes: object) -> dict:
            args = dict(kill=kill, resumed=resumed, notices=2, ledger_left=False, bad_request=False)
            args.update(changes)
            return aj.crash_resume_verdict(**args)

        repeated = aj.ResumeResult(0, False, True, {"echo": 2}, {"echo": 4}, 1.0)
        lost = aj.ResumeResult(0, False, True, {"echo": 2}, {"echo": 2}, 1.0)
        late_kill = aj.KillResult(True, True, False, True, {"echo": 3}, 1.0, 0)
        bad_kill = aj.KillResult(False, False, True, True, {}, 1.0, 0)
        timed_out = aj.ResumeResult(None, True, True, {"echo": 2}, {"echo": 2}, 9.0)
        cases = {
            "repeat": (verdict(resumed=repeated), "dispatch_mismatch"),
            "lost": (verdict(resumed=lost), "resume_failed"),
            "late kill": (verdict(kill=late_kill), "kill_not_between_calls"),
            "no kill": (verdict(kill=bad_kill), "kill_failed"),
            "timeout": (verdict(resumed=timed_out), "resume_failed"),
            "no notice": (verdict(notices=0), "no_ledger_notice_seen"),
            "ledger left": (verdict(ledger_left=True), "ledger_not_removed"),
            "bad request": (verdict(bad_request=True), "bad_provider_request"),
        }
        for label, (out, reason) in cases.items():
            with self.subTest(label):
                self.assertFalse(out["pass"])
                self.assertEqual(out["reason"], reason)

    def test_scheduled_journey_commands_target_the_agent_job_and_run_due(self) -> None:
        from datetime import datetime, timezone
        due = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        add = aj.cron_add_argv(Path("/bin/za"), Path("/r"), due)
        self.assertEqual(
            add,
            ["/bin/za", "--config-dir", "/r/config", "cron", "add-at", "--agent", "golden",
             "--prompt", "2030-01-02T03:04:05Z", aj.CR_PROMPT],
        )
        self.assertEqual(
            aj.run_due_argv(Path("/bin/za"), Path("/r")),
            ["/bin/za", "--config-dir", "/r/config", "cron", "run-due"],
        )

    def test_resume_ledgers_finds_only_scheduled_resume_files(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            resume_dir = root / "home" / "cron" / "resume"
            resume_dir.mkdir(parents=True)
            (resume_dir / "job-1.ledger").write_text("x")
            (root / "other.ledger").write_text("x")
            (resume_dir / "note.txt").write_text("x")
            self.assertEqual(aj.resume_ledgers(root), [resume_dir / "job-1.ledger"])

    def test_scheduled_due_verdict_fails_closed(self) -> None:
        good = dict(
            control_seen=True, sampled=True, ledger_seen_mid_run=True, listeners={}, exit_code=0, timed_out=False,
            group_clean=True, counts={"echo": 3}, ledger_left=False, bad_request=False,
        )
        self.assertTrue(aj.scheduled_due_verdict(**good)["pass"])
        cases = {
            "blind probe": ({"control_seen": False}, "listener_probe_blind"),
            "not sampled": ({"sampled": False}, "tree_not_sampled_mid_run"),
            "listener": ({"listeners": {"1": ["127.0.0.1:80"]}}, "listener_found"),
            "timeout": ({"timed_out": True, "exit_code": None}, "run_due_timed_out"),
            "bad exit": ({"exit_code": 1}, "unexpected_exit"),
            "dirty group": ({"group_clean": False}, "group_not_clean"),
            "repeat": ({"counts": {"echo": 4}}, "dispatch_mismatch"),
            "short": ({"counts": {"echo": 2}}, "dispatch_mismatch"),
            "ledger left": ({"ledger_left": True}, "ledger_not_removed"),
            "no ledger mid-run": ({"ledger_seen_mid_run": False}, "no_ledger_during_run"),
            "bad request": ({"bad_request": True}, "bad_provider_request"),
        }
        for label, (change, reason) in cases.items():
            with self.subTest(label):
                out = aj.scheduled_due_verdict(**{**good, **change})
                self.assertFalse(out["pass"])
                self.assertEqual(out["reason"], reason)

    def test_a_tree_that_exited_during_the_sample_does_not_count(self) -> None:
        class Proc:
            pid = 42

            def __init__(self, polls: list) -> None:
                self.polls = polls

            def poll(self):
                return self.polls.pop(0)

        calls = []

        def inspect(pid):
            calls.append(pid)
            return {"42": ["127.0.0.1:9"]}

        # Alive before and after: the sample counts and carries the listeners.
        self.assertEqual(
            aj.sample_tree_while_alive(Proc([None, None]), inspect),
            (True, {"42": ["127.0.0.1:9"]}),
        )
        # Exited before the sample: never inspected.
        calls.clear()
        self.assertEqual(aj.sample_tree_while_alive(Proc([0]), inspect), (False, {}))
        self.assertEqual(calls, [])
        # Exited during the inspection: a "clean" reading must not count.
        sampled, _ = aj.sample_tree_while_alive(Proc([None, 0]), lambda pid: {})
        self.assertFalse(sampled)

    def test_add_due_job_reports_a_hung_cli_as_a_setup_failure(self) -> None:
        import datetime as dt
        with tempfile.TemporaryDirectory() as d:
            original = aj.ADD_TIMEOUT
            aj.ADD_TIMEOUT = 0.2
            try:
                fake = Path(d) / "slow"
                fake.write_text("#!/bin/sh\nsleep 5\n")
                fake.chmod(0o755)
                ok, detail = aj.add_due_job(fake, Path(d), {}, dt.datetime.now(dt.timezone.utc))
            finally:
                aj.ADD_TIMEOUT = original
        self.assertFalse(ok)
        self.assertIn("timed out", detail)

    def test_concurrent_once_verdict_fails_closed(self) -> None:
        done, busy = aj.RUN_DUE_DONE_TEXT, aj.RUN_DUE_BUSY_TEXT
        good = dict(
            exit_codes=[0, 0], outputs=[f"x {done}", f"y {busy}"], group_clean=True,
            counts={"echo": 3}, ledger_left=False, bad_request=False,
        )
        self.assertTrue(aj.concurrent_once_verdict(**good)["pass"])
        cases = {
            "both ran": ({"outputs": [done, done], "counts": {"echo": 6}}, "not_one_runner_and_one_refusal"),
            "both refused": ({"outputs": [busy, busy], "counts": {}}, "not_one_runner_and_one_refusal"),
            "double dispatch": ({"counts": {"echo": 6}}, "dispatch_mismatch"),
            "bad exit": ({"exit_codes": [0, 1]}, "unexpected_exit"),
            "timeout": ({"exit_codes": [None, 0]}, "unexpected_exit"),
            "dirty group": ({"group_clean": False}, "group_not_clean"),
            "ledger left": ({"ledger_left": True}, "ledger_not_removed"),
            "bad request": ({"bad_request": True}, "bad_provider_request"),
        }
        for label, (change, reason) in cases.items():
            with self.subTest(label):
                out = aj.concurrent_once_verdict(**{**good, **change})
                self.assertFalse(out["pass"])
                self.assertEqual(out["reason"], reason)

    def test_retry_budget_and_policy_deny_verdicts_fail_closed(self) -> None:
        good = dict(exit_code=0, timed_out=False, group_clean=True, counts={}, elapsed=1.0)
        ok = aj.retry_budget_verdict(provider_requests=2, **good)
        self.assertTrue(ok["pass"], ok)
        for label, change, reason in (
            ("multiplied", {"provider_requests": 4}, "retries_multiplied_the_cap"),
            ("never ran", {"provider_requests": 0}, "job_did_not_reach_provider"),
            ("tool ran", {"counts": {"echo": 1}}, "unexpected_tool_dispatch"),
            ("bad exit", {"exit_code": 1}, "unexpected_exit"),
            ("timeout", {"timed_out": True, "exit_code": None}, "run_due_timed_out"),
            ("dirty", {"group_clean": False}, "group_not_clean"),
            ("no backoff", {"elapsed": 0.05}, "no_retry_backoff_observed"),
        ):
            with self.subTest("retry " + label):
                out = aj.retry_budget_verdict(**{**good, "provider_requests": 2, **change})
                self.assertEqual(out["reason"], reason)

        deny = dict(
            exit_code=0, timed_out=False, group_clean=True, elapsed=0.5,
            provider_requests=0, counts={}, list_output="last=x (error)",
            job_outputs=["blocked by security policy: autonomy is read-only"],
        )
        self.assertTrue(aj.policy_deny_verdict(**deny)["pass"])
        for label, change, reason in (
            ("never ran", {"list_output": "last=x (ok)"}, "job_did_not_run_and_fail"),
            ("other failure", {"job_outputs": ["cron target admission failed: x"]}, "failure_was_not_the_read_only_policy_block"),
            ("different policy block", {"job_outputs": ["blocked by security policy: rate limit exceeded"]}, "failure_was_not_the_read_only_policy_block"),
            ("no output", {"job_outputs": []}, "failure_was_not_the_read_only_policy_block"),
            ("reached provider", {"provider_requests": 1}, "denied_job_reached_provider_or_tool"),
            ("tool ran", {"counts": {"echo": 1}}, "denied_job_reached_provider_or_tool"),
            ("retried", {"elapsed": 9.0}, "denial_was_retried"),
            ("bad exit", {"exit_code": 2}, "unexpected_exit"),
            ("timeout", {"timed_out": True, "exit_code": None}, "run_due_timed_out"),
            ("dirty", {"group_clean": False}, "group_not_clean"),
        ):
            with self.subTest("deny " + label):
                self.assertEqual(
                    aj.policy_deny_verdict(**{**deny, **change})["reason"], reason
                )

    def test_cost_stop_verdict_fails_closed(self) -> None:
        control = dict(exit_code=0, timed_out=False, group_clean=True, requests=4,
                       counts={"echo": 3}, output="FINAL")
        stopped = dict(exit_code=1, timed_out=False, group_clean=True, requests=1,
                       counts={"echo": 1}, output="Error: Budget exceeded: $10")
        ok = aj.cost_stop_verdict(control=control, stopped=stopped, bad_request=False)
        self.assertTrue(ok["pass"], ok)
        cases = {
            "bad request": (control, stopped, True, "bad_provider_request"),
            "control short": ({**control, "requests": 2}, stopped, False, "control_did_not_complete"),
            "control failed": ({**control, "exit_code": 1}, stopped, False, "control_did_not_complete"),
            "control dispatch": ({**control, "counts": {"echo": 2}}, stopped, False, "control_dispatch_mismatch"),
            "not stopped": (control, {**stopped, "exit_code": 0}, False, "limit_did_not_stop_the_run"),
            "no message": (control, {**stopped, "output": "boom"}, False, "no_budget_message"),
            "called after": (control, {**stopped, "requests": 2}, False, "provider_called_after_limit"),
            "extra dispatch": (control, {**stopped, "counts": {"echo": 2}}, False, "stopped_dispatch_mismatch"),
            "stop timeout": (control, {**stopped, "timed_out": True, "exit_code": None}, False, "stopped_timed_out"),
            "control dirty": ({**control, "group_clean": False}, stopped, False, "control_group_not_clean"),
        }
        for label, (c, st, bad, reason) in cases.items():
            with self.subTest(label):
                out = aj.cost_stop_verdict(control=c, stopped=st, bad_request=bad)
                self.assertFalse(out["pass"])
                self.assertEqual(out["reason"], reason)

    def test_usage_response_adds_usage_to_plain_and_streamed_replies(self) -> None:
        reply = aj.scripted_reply({"messages": []}, aj.CR_CALLS, "END")
        plain, _ = aj.usage_response_bytes(reply, False, 7)
        self.assertEqual(json.loads(plain)["usage"]["prompt_tokens"], 7)
        streamed, kind = aj.usage_response_bytes(reply, True, 7)
        self.assertEqual(kind, "text/event-stream")
        self.assertIn(b'"usage"', streamed)
        self.assertTrue(streamed.endswith(b"data: [DONE]\n\n"))
        untouched, _ = aj.usage_response_bytes(reply, False, None)
        self.assertNotIn("usage", json.loads(untouched))

    def test_read_job_outputs_reads_the_cron_database_read_only(self) -> None:
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(aj.read_job_outputs(root), [])
            db_dir = root / "home" / "cron"
            db_dir.mkdir(parents=True)
            conn = sqlite3.connect(db_dir / "jobs.db")
            conn.execute("CREATE TABLE cron_jobs (id TEXT, last_output TEXT)")
            conn.execute("INSERT INTO cron_jobs VALUES ('a', 'blocked by security policy: x')")
            conn.execute("INSERT INTO cron_jobs VALUES ('b', NULL)")
            conn.commit()
            conn.close()
            self.assertEqual(aj.read_job_outputs(root), ["blocked by security policy: x"])

    def test_config_knobs_render_only_when_asked(self) -> None:
        argv = aj.counting_fixture_argv("/py", Path("/fx.py"), Path("/c.log"))
        plain = aj.render_autonomy_config(Path("/r"), 1, argv, 6)
        for absent in ("max_execution_tree_iterations", "scheduler_retries", "[cost]", "pricing"):
            self.assertNotIn(absent, plain)
        self.assertIn('level = "supervised"', plain)
        tuned = aj.render_autonomy_config(
            Path("/r"), 1, argv, 6, tree_cap=2, scheduler_retries=3, backoff_ms=9,
            risk_level="readonly", daily_limit_usd=0.5, price_per_million=7.0,
        )
        for present in (
            "max_execution_tree_iterations = 2", "scheduler_retries = 3",
            "provider_backoff_ms = 9", 'level = "readonly"', "daily_limit_usd = 0.5",
            "pricing = { golden = 7.0 }",
        ):
            self.assertIn(present, tuned)

    def test_provider_fail_status_answers_every_completion_with_that_status(self) -> None:
        import urllib.error, urllib.request
        provider = aj.ScriptedProvider(aj.CR_CALLS, "END", fail_status=500)
        server, thread = provider.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                data=json.dumps({"messages": []}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(caught.exception.code, 500)
            self.assertEqual(provider.requests, 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_exit_no_orphans_verdict_fails_closed(self) -> None:
        clean = dict(exited=True, exit_code=0, leftover=[], counts={"echo": 3}, signalled=False)
        term = dict(exited=True, exit_code=-15, leftover=[], counts={"echo": 2}, signalled=True)
        self.assertTrue(aj.exit_no_orphans_verdict(clean_exit=clean, terminated=term)["pass"])
        cases = {
            "clean left process": ({**clean, "leftover": ["python"]}, term, "normal_exit_left_processes"),
            "term left process": (clean, {**term, "leftover": ["python"]}, "sigterm_left_processes"),
            "agent hung on term": (clean, {**term, "exited": False, "exit_code": None}, "sigterm_agent_did_not_exit"),
            "clean hung": ({**clean, "exited": False}, term, "normal_exit_agent_did_not_exit"),
            "control incomplete": ({**clean, "counts": {"echo": 2}}, term, "control_did_not_complete"),
            "control bad exit": ({**clean, "exit_code": 1}, term, "control_did_not_complete"),
            "term too early": (clean, {**term, "counts": {"echo": 1}}, "sigterm_not_mid_run"),
            "term finished normally": (clean, {**term, "exit_code": 0}, "agent_did_not_die_of_sigterm"),
            "failed without the signal": (clean, {**term, "exit_code": 1}, "agent_did_not_die_of_sigterm"),
            "signal never delivered": (clean, {**term, "exit_code": 1, "signalled": False}, "sigterm_not_delivered"),
            "enumeration failed": (clean, {**term, "leftover": [aj.ENUMERATION_FAILED]}, "sigterm_left_processes"),
        }
        for label, (c, t, reason) in cases.items():
            with self.subTest(label):
                out = aj.exit_no_orphans_verdict(clean_exit=c, terminated=t)
                self.assertFalse(out["pass"])
                self.assertEqual(out["reason"], reason)

    def test_group_wait_never_reads_a_failed_listing_as_empty(self) -> None:
        original = aj.base.live_group_members
        aj.base.live_group_members = lambda pgid: None
        try:
            self.assertEqual(aj._wait_group_empty(1, 0.1), [aj.ENUMERATION_FAILED])
        finally:
            aj.base.live_group_members = original

    def test_group_wait_detects_a_child_that_outlives_its_killed_leader(self) -> None:
        """Negative control: a real orphan in the leader's group is reported."""
        import os, signal, subprocess
        leader = subprocess.Popen(
            ["/bin/sh", "-c", "sleep 30 & wait"],
            start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.5)  # let the shell start its child
            os.kill(leader.pid, signal.SIGKILL)
            leader.wait(timeout=5)
            leftover = aj._wait_group_empty(leader.pid, 0.5)
            self.assertTrue(leftover, "an orphan sleeping in the group must be seen")
            self.assertNotEqual(leftover, [aj.ENUMERATION_FAILED])
        finally:
            try:
                os.killpg(leader.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.assertEqual(aj._wait_group_empty(leader.pid, 3.0), [])

    def test_config_points_at_the_counting_fixture_and_allows_enough_iterations(self) -> None:
        argv = aj.counting_fixture_argv("/py", Path("/fx.py"), Path("/c.log"))
        cfg = aj.render_autonomy_config(Path("/r"), 1234, argv, 6)
        self.assertIn("max_tool_iterations = 6", cfg)
        self.assertIn('command = "/py"', cfg)
        self.assertIn("127.0.0.1:1234", cfg)

    def test_all_cases_includes_autonomy_modes_without_changing_existing(self) -> None:
        self.assertEqual(
            runner.ALL_CASES,
            runner.MODES + runner.GOVERNANCE_MODES + runner.AUTONOMY_MODES,
        )
        self.assertEqual(len(runner.MODES + runner.GOVERNANCE_MODES), 9)

    def test_isolated_import_and_help(self) -> None:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("golden_journey.py")), "--help"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
