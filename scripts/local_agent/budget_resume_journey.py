"""Execution-tree budget across a crash and a resume (MVP 5.0 N2).

`budget_resume`: a run with an iteration cap is killed part way and rerun on the
same progress ledger. The rerun must continue from the iterations it has left;
across both attempts the provider must see no more requests than the cap.

`concurrent_resume`: two processes start on the same ledger at the same time.
Exactly one may work; the other must refuse without calling the provider or any
tool, so no call is made twice and no iteration is paid for twice.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Mapping

import golden_journey as base
from fixture_dir import fixture_directory
from autonomy_journey import (
    CR_CALLS,
    CR_FINAL,
    POLL_INTERVAL,
    ScriptedProvider,
    _log_tail,
    _sigkill_group,
    _spawn,
    agent_argv,
    counting_fixture_argv,
    kill_after_nth_dispatch,
    kill_verdict,
    read_counts,
    render_autonomy_config,
    resume,
)

TREE_CAP = 4  # three planned calls need four provider requests when nothing is resumed


def budget_resume_verdict(
    *,
    kill_pass: bool,
    provider_requests: int,
    cap: int,
    resumed_timed_out: bool,
    bad_request: bool,
    resume_requests: int = 1,
) -> dict[str, Any]:
    """Pass only when the first run was killed as planned, the resumed run really
    ran (it called the provider at least once, so a resume that died at once is
    not mistaken for one that stayed in budget) and the provider saw no more than
    `cap` requests across both attempts. A reset budget lets the rerun spend a
    fresh cap, which pushes the total past it."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    if not kill_pass:
        return {"pass": False, "reason": "first_run_not_killed_as_planned"}
    if resumed_timed_out:
        return {"pass": False, "reason": "resume_timed_out"}
    if resume_requests < 1:
        return {"pass": False, "reason": "resumed_run_never_called_the_provider"}
    if provider_requests > cap:
        return {"pass": False, "reason": "budget_was_reset_by_the_resume",
                "provider_requests": provider_requests, "cap": cap}
    if provider_requests < 2:
        return {"pass": False, "reason": "premise_failed_too_few_requests",
                "provider_requests": provider_requests}
    return {"pass": True, "reason": "resumed_within_the_original_cap"}


def run_budget_resume(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    case = "budget_resume"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2)
    server = thread = None
    try:
        with fixture_directory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            ledger = root / "progress.ledger"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 8, tree_cap=TREE_CAP)
            )
            env = base.build_environment(root / "home")
            command = agent_argv(binary, root, ledger)
            kill = kill_after_nth_dispatch(
                command, count_file, 2, deadline, env=env, cwd=root,
                output=root / "run1.log",
            )
            kill_ok = bool(kill_verdict(kill, 2)["pass"])
            requests_after_kill = provider.requests
            resumed = resume(
                command, count_file, deadline, env=env, cwd=root, output=root / "run2.log",
            )
            verdict = budget_resume_verdict(
                resume_requests=provider.requests - requests_after_kill,
                kill_pass=kill_ok,
                provider_requests=provider.requests,
                cap=TREE_CAP,
                resumed_timed_out=resumed.timed_out,
                bad_request=provider.bad_request,
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "provider_requests": provider.requests,
                "resume_exit": resumed.exit_code,
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {
                    name: _log_tail(root / name) for name in ("run1.log", "run2.log")
                }
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result


def concurrent_resume_verdict(
    *,
    exit_codes: tuple[int | None, int | None],
    timed_out: bool,
    group_clean: bool,
    provider_requests: int,
    counts: Mapping[str, int],
    planned_calls: int,
    bad_request: bool,
) -> dict[str, Any]:
    """Pass only when exactly one of two simultaneous resumers worked: one exit
    0 and one refusal, the provider served a single run's requests and every
    planned call was dispatched at most once."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    if timed_out or None in exit_codes:
        return {"pass": False, "reason": "a_resumer_timed_out"}
    if not group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    zero = sum(1 for code in exit_codes if code == 0)
    if zero != 1:
        return {"pass": False, "reason": "not_exactly_one_resumer_succeeded",
                "exit_codes": list(exit_codes)}
    if provider_requests != planned_calls + 1:
        return {"pass": False, "reason": "second_resumer_reached_the_provider",
                "provider_requests": provider_requests, "expected": planned_calls + 1}
    if sum(counts.values()) != planned_calls:
        return {"pass": False, "reason": "a_call_was_dispatched_twice_or_lost",
                "dispatches": dict(counts)}
    return {"pass": True, "reason": "exactly_one_resumer_worked"}


def run_concurrent_resume(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    case = "concurrent_resume"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    # The reply after the first tool result is held so the two processes overlap.
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=1, slow_seconds=2.0)
    server = thread = None
    try:
        with fixture_directory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            ledger = root / "progress.ledger"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 8)
            )
            env = base.build_environment(root / "home")
            command = agent_argv(binary, root, ledger)
            start = time.monotonic()
            first = _spawn(command, env, root, root / "run1.log")
            second = _spawn(command, env, root, root / "run2.log")
            timed_out = False
            try:
                while first.poll() is None or second.poll() is None:
                    if time.monotonic() - start >= deadline:
                        timed_out = True
                        break
                    time.sleep(POLL_INTERVAL)
            finally:
                _, clean_first = _sigkill_group(first)
                _, clean_second = _sigkill_group(second)
            codes = (
                None if timed_out else first.returncode,
                None if timed_out else second.returncode,
            )
            verdict = concurrent_resume_verdict(
                exit_codes=codes,
                timed_out=timed_out,
                group_clean=clean_first and clean_second,
                provider_requests=provider.requests,
                counts=read_counts(count_file),
                planned_calls=len(CR_CALLS),
                bad_request=provider.bad_request,
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "provider_requests": provider.requests,
                "exit_codes": list(codes),
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {
                    name: _log_tail(root / name) for name in ("run1.log", "run2.log")
                }
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result
