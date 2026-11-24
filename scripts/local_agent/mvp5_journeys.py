#!/usr/bin/env python3
"""MVP 5.0 autonomy gate catalogue (HORO-2617).

Every row of `docs/local-agent/mvp-5-gate.md` is classified exactly once:

* HERMETIC: needs only fakes, loopback fixtures and in-repo code. It cites the
  Rust tests and/or golden journeys that carry the evidence; this module only
  checks that every citation still resolves.
* NOT_VERIFIED / DEFERRED: written down with the reason and an owner action,
  citing nothing, because nothing here may be read as a pass.

The module executes no journey, builds nothing and writes no files. The only
thing it can establish is catalogue consistency. Results of runs live in the
gate document and on the Jira tickets, never here.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERMETIC = "HERMETIC"
NOT_VERIFIED = "NOT_VERIFIED"
DEFERRED = "DEFERRED"
CLASSIFICATIONS = (HERMETIC, NOT_VERIFIED, DEFERRED)

GOLDEN = "scripts/local_agent/golden_journey.py"


@dataclass(frozen=True)
class RustTest:
    path: str
    name: str


@dataclass(frozen=True)
class Journey:
    id: str
    title: str
    classification: str
    expected: tuple[str, ...]
    rust_tests: tuple[RustTest, ...] = ()
    golden_cases: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()
    owner_action: str = ""


def _t(path: str, *names: str) -> tuple[RustTest, ...]:
    return tuple(RustTest(path, name) for name in names)


HISTORY = "crates/zeroclaw-runtime/src/agent/history.rs"
LEDGER = "crates/zeroclaw-runtime/src/agent/progress_ledger.rs"
EXECUTOR = "crates/zeroclaw-runtime/src/agent/tool_execution.rs"
LOOP = "crates/zeroclaw-runtime/src/agent/loop_.rs"
SCHEDULER = "crates/zeroclaw-runtime/src/cron/scheduler.rs"
GRAPH = "tests/component/minimal_profile_feature_graph.rs"

# The nine golden journeys MVP 4.0 shipped, kept in the cumulative gate.
FOUR_ZERO_GOLDEN = (
    "granted",
    "ungranted",
    "provider_timeout",
    "cancellation",
    "recovery",
    "policy_deny",
    "policy_ask_denied",
    "audit_record",
    "managed_unavailable",
)
FIVE_ZERO_GOLDEN = (
    "crash_resume",
    "scheduled_crash_resume",
    "scheduled_due",
    "scheduled_concurrent_once",
    "retry_budget_shared",
    "scheduled_policy_deny",
    "cost_budget_stop",
    "exit_no_orphans",
    "scheduled_tool_deny",
    "budget_resume",
    "concurrent_resume",
    "background_no_orphans",
)

JOURNEYS: tuple[Journey, ...] = (
    Journey(
        "MVP5-H1",
        "session state is written atomically and privately",
        HERMETIC,
        ("A crash before the rename leaves the previous state loadable.",
         "The state file is private even when it replaces a world-readable file."),
        _t(
            HISTORY,
            "session_state_save_round_trips_through_the_atomic_writer",
            "session_state_file_is_private_even_when_replacing_a_world_readable_file",
            "a_crash_before_the_rename_leaves_the_previous_state_loadable",
        ),
    ),
    Journey(
        "MVP5-H2",
        "cron run-due runs due jobs once under an exclusive lock, with no listener",
        HERMETIC,
        ("A due job runs once and the process exits 0 with a clean group.",
         "Two concurrent runners execute the job once; the other is refused.",
         "No listening socket exists in the process tree."),
        _t(
            SCHEDULER,
            "run_due_once_runs_each_overdue_job_once_and_returns",
            "run_due_once_honors_the_scheduler_kill_switch",
        ),
        ("scheduled_due", "scheduled_concurrent_once"),
    ),
    Journey(
        "MVP5-H3",
        "a scheduled agent job is bounded and a policy denial is not retried",
        HERMETIC,
        ("The wall-clock cap covers all attempts of one job.",
         "Only recoverable agent failures are retried.",
         "A policy-denied job gets exactly one attempt."),
        _t(
            SCHEDULER,
            "agent_job_ends_as_timed_out_across_all_retries",
            "only_recoverable_agent_failures_are_retried",
            "policy_denied_agent_job_gets_exactly_one_attempt",
        ),
        ("scheduled_policy_deny",),
    ),
    Journey(
        "MVP5-H4",
        "retries spend one execution-tree budget",
        HERMETIC,
        ("Retries of one job cannot multiply the execution-tree cap.",
         "A job started inside a budgeted turn spends the caller's cap."),
        _t(
            SCHEDULER,
            "scheduled_retries_spend_one_shared_execution_tree_budget",
            "a_job_started_inside_a_budgeted_turn_spends_the_callers_cap",
        ),
        ("retry_budget_shared",),
    ),
    Journey(
        "MVP5-H5",
        "a killed single-shot run resumes from a digest-only ledger",
        HERMETIC,
        ("A finished call is not repeated; an unfinished call is never re-run.",
         "A call that failed earlier is reported as failed, not as done.",
         "The ledger holds only digests, is private and refuses another prompt.",
         "The ledger follows the message, not the interactive flag."),
        _t(
            LEDGER,
            "a_fresh_run_executes_and_records_only_digests",
            "the_ledger_file_is_private",
            "a_resumed_run_skips_completed_calls_and_never_reruns_unfinished_ones",
            "a_call_that_failed_earlier_is_reported_as_failed_not_as_done",
            "a_nested_run_with_no_ledger_does_not_see_its_parents",
            "a_ledger_for_a_different_prompt_is_refused",
            "a_torn_last_line_is_ignored_and_a_finished_run_leaves_no_ledger",
        )
        + _t(
            EXECUTOR,
            "a_resumed_run_does_not_repeat_a_completed_side_effect",
            "a_call_that_failed_earlier_is_not_reported_as_done",
            "a_call_that_started_but_never_finished_is_not_run_again",
        )
        + _t(LOOP, "a_progress_ledger_follows_the_message_not_the_interactive_flag"),
        ("crash_resume",),
    ),
    Journey(
        "MVP5-H6",
        "a job claimed by a dead run-due runner resumes once",
        HERMETIC,
        ("The ledger is keyed by job id and due slot and cannot escape its directory.",
         "The ledger is removed only after the run is durably recorded.",
         "A rerun after a killed runner completes the job with its side effect counted once."),
        _t(
            SCHEDULER,
            "scheduled_resume_ledger_is_per_job_and_due_slot_and_agent_only",
            "the_resume_ledger_file_name_cannot_escape_its_directory",
            "a_durably_recorded_run_reports_its_slot_as_settled",
        ),
        ("scheduled_crash_resume",),
    ),
    Journey(
        "MVP5-H7",
        "a cost limit stops the run before the next provider call",
        HERMETIC,
        ("A priced reply that crosses the daily limit stops the run with a budget message.",
         "No provider request follows; a roomy limit lets the same job finish."),
        golden_cases=("cost_budget_stop",),
    ),
    Journey(
        "MVP5-H8",
        "the agent leaves no process behind in its own group (process half only)",
        HERMETIC,
        ("After exit 0 and after SIGTERM the leader's process group is empty, unaided.",),
        golden_cases=("exit_no_orphans",),
    ),
    Journey(
        "MVP5-H9",
        "local-agent-minimal stays exactly agent-core",
        HERMETIC,
        ("local-agent-minimal == [agent-core] and is never a default member.",
         "local-browser and local-desktop stay out of minimal, default and installer rows."),
        _t(
            GRAPH,
            "minimal_profile_is_exactly_agent_core_and_never_a_default",
            "local_capabilities_stay_out_of_minimal_default_and_installer_rows",
        ),
    ),
    Journey(
        "MVP5-G1",
        "cumulative golden journeys: the nine from 4.0 plus the eight new ones",
        HERMETIC,
        ("All seventeen cases are registered in the one runner and pass on the packaged binary.",),
        golden_cases=FOUR_ZERO_GOLDEN + FIVE_ZERO_GOLDEN,
    ),
    Journey(
        "MVP5-B1",
        "budget table: size, cold start, idle memory, listeners, idle tree",
        HERMETIC,
        ("Size at most 25 MB, cold start at most 500 ms, idle RSS at most 60 MB "
         "(median, not NOISY), zero listeners, idle tree empty after run-due.",),
        scripts=(
            "scripts/local_agent/runtime_bench.py",
            "scripts/ci/binary_size_report.py",
            "scripts/local_agent/process_tree_bench.py",
            "scripts/local_agent/listener_probe.py",
        ),
    ),
    Journey(
        "MVP5-H10",
        "background work stops with its parent: exit, SIGTERM and SIGKILL, processes and task rows",
        HERMETIC,
        ("A unique sleep run by a background delegate (foreground or backgrounded by a "
         "script) is gone after the parent exits, is sent SIGTERM or is killed with "
         "SIGKILL, and no task row stays running for a dead owner.",),
        rust_tests=_t(
            "crates/zeroclaw-runtime/src/child_reaper.rs",
            "the_watchdog_kills_a_registered_group_when_its_pipe_closes",
            "a_dead_owners_running_rows_become_lost_and_others_are_left_alone",
            "a_watchdog_run_by_anyone_but_its_parent_exits_without_acting",
        ),
        golden_cases=("background_no_orphans",),
    ),
    Journey(
        "MVP5-H11",
        "the execution-tree budget survives a crash and resume, and a ledger has one owner",
        HERMETIC,
        ("A resumed run continues from the iterations it has left; a larger limit on resume "
         "buys nothing; a spend cut off at any point counts once; a second opener of a held "
         "ledger is refused.",),
        rust_tests=_t(
            "crates/zeroclaw-runtime/src/agent/progress_ledger.rs",
            "a_second_opener_of_a_held_ledger_is_refused_without_touching_it",
            "a_ledger_removed_by_its_owner_is_never_used_by_a_waiter",
            "a_spend_cut_off_at_any_point_still_counts_exactly_once",
        )
        + _t(
            "crates/zeroclaw-runtime/src/agent/execution_tree_budget.rs",
            "a_resumed_run_continues_from_what_is_left_and_is_never_refunded",
            "a_larger_configured_limit_on_resume_buys_nothing",
            "spending_after_the_ledger_detached_is_refused_not_lost",
        ),
        golden_cases=("budget_resume", "concurrent_resume"),
    ),
    Journey(
        "MVP5-H12",
        "a scheduled job cannot run a policy-denied tool, is not retried, delivers nothing and leaks no credential",
        HERMETIC,
        ("For each egress route (http_request, web_fetch, shell curl) the job makes one "
         "provider request, the receiver sees zero connections while a positive control "
         "reaches it, the audit holds only a digest and no synthetic credential is in any "
         "file the run wrote.",),
        rust_tests=_t(
            "crates/zeroclaw-runtime/src/agent/turn/call_prep.rs",
            "a_denied_call_ends_an_unattended_turn_and_nothing_else_in_the_round_runs",
        )
        + _t(
            "crates/zeroclaw-runtime/src/cron/scheduler.rs",
            "only_recoverable_agent_failures_are_retried",
        ),
        golden_cases=("scheduled_tool_deny",),
    ),
    Journey(
        "MVP5-N4",
        "max_actions_per_hour is a per-process budget (founder decision D3)",
        NOT_VERIFIED,
        ("The limit is documented as per-process; no test shows a bypass across "
         "processes.",),
        owner_action="State the per-process scope in operator documentation.",
    ),
    Journey(
        "MVP5-N5",
        "multi-hour soak, real OS trigger, cloud-LLM nondeterminism, Linux, Windows, Intel",
        DEFERRED,
        ("None of these is part of the hermetic MVP 5.0 gate.",),
        owner_action="Founder decision when any of them becomes a release criterion.",
    ),
    Journey(
        "MVP5-N6",
        "required hosted CI and signed builds",
        DEFERRED,
        ("Hosted CI cannot run (org Actions budget $0) and releases ship unsigned "
         "under an earlier founder decision.",),
        owner_action="Restore Actions budget; Developer-ID signing and notarization.",
    ),
)


def _read(repo: Path, rel: str, cache: dict[str, str]) -> str:
    if rel not in cache:
        try:
            cache[rel] = (repo / rel).read_text(encoding="utf-8")
        except OSError:
            cache[rel] = ""
    return cache[rel]


def _registered_golden_cases(source: str) -> set[str]:
    """Case names the runner registers, read from its source text."""
    names: set[str] = set()
    for block in re.finditer(
        r"^(MODES|GOVERNANCE_MODES|AUTONOMY_MODES)\b[^=]*=\s*\((.*?)\)\s*$",
        source,
        flags=re.S | re.M,
    ):
        names.update(re.findall(r'"([a-z_]+)"', block.group(2)))
    return names


def find_problems(repo: Path, journeys: tuple[Journey, ...] = JOURNEYS) -> list[str]:
    """Return consistency problems; empty means the catalogue is sound."""
    problems: list[str] = []
    seen: set[str] = set()
    cache: dict[str, str] = {}
    registered = _registered_golden_cases(_read(repo, GOLDEN, cache))
    for journey in journeys:
        if journey.id in seen:
            problems.append(f"{journey.id}: duplicate id")
        seen.add(journey.id)
        if journey.classification not in CLASSIFICATIONS:
            problems.append(f"{journey.id}: unknown classification")
        if not journey.expected:
            problems.append(f"{journey.id}: expected results required")
        cites = bool(journey.rust_tests or journey.golden_cases or journey.scripts)
        if journey.classification == HERMETIC:
            if not cites:
                problems.append(f"{journey.id}: hermetic journey cites nothing")
        else:
            if not journey.owner_action:
                problems.append(f"{journey.id}: owner_action required")
            if cites:
                problems.append(f"{journey.id}: {journey.classification} cites no evidence")
        for test in journey.rust_tests:
            source = _read(repo, test.path, cache)
            if not re.search(rf"\bfn {re.escape(test.name)}\s*\(", source):
                problems.append(f"{journey.id}: {test.path}::{test.name} not found")
        for case in journey.golden_cases:
            if case not in registered:
                problems.append(f"{journey.id}: golden case {case} not registered")
        for script in journey.scripts:
            if not (repo / script).is_file():
                problems.append(f"{journey.id}: script {script} not found")
    return problems


def report(journeys: tuple[Journey, ...] = JOURNEYS) -> dict[str, object]:
    """Summarise without claiming any journey passed."""
    return {
        "executed": [],
        "journeys": [
            {
                "id": j.id,
                "title": j.title,
                "classification": j.classification,
                "status": "not-run-here (results live in the gate document)",
            }
            for j in journeys
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    repo = Path(__file__).resolve().parents[2]
    problems = find_problems(repo)
    if args.json:
        print(json.dumps(report(), indent=2, sort_keys=True))
    for problem in problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
