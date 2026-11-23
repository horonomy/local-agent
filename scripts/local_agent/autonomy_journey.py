"""Autonomy journey harness (HORO-2609, MVP 5.0): kill-and-resume plus per-call
dispatch counting against a built binary and the loopback scripted provider.

Later golden cases (crash_resume, scheduled_crash_resume, background_exit,
retry_budget_shared, cost_budget_stop, scheduled_policy_deny) compose the
helpers here. Everything is bounded by a caller deadline and fails closed: a
verdict can only pass on an observed dispatch. Pure builders and verdicts need
no binary.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

import golden_journey as base

# Autonomy modes are registered in golden_journey.AUTONOMY_MODES (the CLI choice
# list); a case ships together with its runner branch in run_autonomy_case.
AUTONOMY_MODES = base.AUTONOMY_MODES

POLL_INTERVAL = 0.02
REAP_TIMEOUT = 2.0

# Fixture wrapped, not modified. Each tools/call appends one `<name>\t<id>\n`
# record with a single O_APPEND write, so the file is complete up to the last
# dispatch even when the whole process group is SIGKILLed. Arguments are never
# recorded.
COUNTING_LAUNCHER = (
    "import os,runpy,sys\n"
    "ns=runpy.run_path(sys.argv[1],run_name='gj_fixture'); orig=ns['dispatch']\n"
    "fd=os.open(sys.argv[2],os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o600)\n"
    "def d(r):\n"
    "    if isinstance(r,dict) and r.get('method')=='tools/call':\n"
    "        p=r.get('params'); p=p if isinstance(p,dict) else {}\n"
    "        n=str(p.get('name','')).replace('\\t',' ').replace('\\n',' ')\n"
    "        i=str(r.get('id','')).replace('\\t',' ').replace('\\n',' ')\n"
    "        os.write(fd,(n+'\\t'+i+'\\n').encode())\n"
    "    return orig(r)\n"
    "ns['serve'].__globals__['dispatch']=d; ns['serve']()"
)


def counting_fixture_argv(python: str | Path, fixture: Path, count_file: Path) -> list[str]:
    """Command line that serves `fixture` and records each tool dispatch."""
    return [str(python), "-c", COUNTING_LAUNCHER, str(fixture), str(count_file)]


def read_dispatches(count_file: Path) -> list[tuple[str, str]]:
    """Complete `(tool name, call id)` records; a torn final line is ignored."""
    try:
        data = count_file.read_bytes()
    except OSError:
        return []
    records = []
    for line in data.decode("utf-8", "replace").split("\n")[:-1]:
        name, _, call_id = line.partition("\t")
        if not name:
            continue  # an unnamed record is not an observed dispatch
        records.append((name, call_id))
    return records


def read_counts(count_file: Path) -> dict[str, int]:
    """Dispatch count per tool name; readable after the writer died."""
    counts: dict[str, int] = {}
    for name, _ in read_dispatches(count_file):
        counts[name] = counts.get(name, 0) + 1
    return counts


def read_counts_by_call_id(count_file: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for _, call_id in read_dispatches(count_file):
        counts[call_id] = counts.get(call_id, 0) + 1
    return counts


@dataclass(frozen=True)
class KillResult:
    observed: bool  # baseline + nth NEW dispatches were recorded before the deadline
    killed: bool  # SIGKILL was delivered to the group
    exited_early: bool  # the child ended before the Nth dispatch
    group_clean: bool  # no live member of the group remains
    counts: dict[str, int]
    elapsed: float
    baseline: int = 0  # records already in the count file before spawn


@dataclass(frozen=True)
class ResumeResult:
    exit_code: int | None
    timed_out: bool
    group_clean: bool
    preserved: dict[str, int]  # counts present before the rerun started
    counts: dict[str, int]  # counts after the rerun ended
    elapsed: float


def _valid_deadline(deadline: float) -> bool:
    return isinstance(deadline, (int, float)) and math.isfinite(deadline) and deadline > 0


def _spawn(
    argv: Sequence[str],
    env: Mapping[str, str] | None,
    cwd: Path | None,
    output: Path | None,
) -> subprocess.Popen[bytes]:
    stream = open(output, "ab") if output is not None else subprocess.DEVNULL
    try:
        return subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT if output is not None else subprocess.DEVNULL,
            env=dict(env) if env is not None else None,
            cwd=cwd,
            start_new_session=True,
        )
    finally:
        # The child owns its copy; close ours before any reap.
        if output is not None:
            stream.close()  # type: ignore[union-attr]


def _sigkill_group(process: subprocess.Popen[bytes]) -> tuple[bool, bool]:
    """SIGKILL the group, reap the leader with a bound; return (sent, clean)."""
    sent = False
    # Theoretical pid reuse after the leader is reaped is accepted: the group id
    # equals the leader pid and members keep the group alive, so reuse needs an
    # empty group first, which is the state being confirmed.
    try:
        os.killpg(process.pid, 9)
        sent = True
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass
    end = time.monotonic() + REAP_TIMEOUT
    while time.monotonic() < end:
        if base.live_group_members(process.pid) == []:
            return sent, True
        time.sleep(POLL_INTERVAL)
    return sent, base.live_group_members(process.pid) == []


def kill_after_nth_dispatch(
    argv: Sequence[str],
    count_file: Path,
    nth: int,
    deadline: float,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    output: Path | None = None,
) -> KillResult:
    """Start `argv` in its own group, SIGKILL the group once `nth` dispatches
    NEW records (beyond those already in `count_file`) are seen, and confirm the
    group is empty. Never waits past `deadline` (plus bounded cleanup).

    The count file is baselined before spawn, so a stale or pre-seeded file
    cannot satisfy the wait; `resume` deliberately reuses the same file.

    Precision: the kill is poll-driven (20 ms) and checks `>= nth`, so
    dispatches landing within one poll can overshoot. The record is written
    before the tool executes, so the kill may land mid-call."""
    if os.name != "posix":
        raise NotImplementedError("owned process groups require POSIX")
    if nth < 1 or not _valid_deadline(deadline):
        return KillResult(False, False, False, True, {}, 0.0)
    baseline = len(read_dispatches(count_file))
    target = baseline + nth
    start = time.monotonic()
    process = _spawn(argv, env, cwd, output)
    observed = exited_early = False
    try:
        while time.monotonic() - start < deadline:
            if len(read_dispatches(count_file)) >= target:
                observed = True
                break
            if process.poll() is not None:
                # Re-read once: the final dispatch may land just before exit.
                observed = len(read_dispatches(count_file)) >= target
                exited_early = not observed
                break
            time.sleep(POLL_INTERVAL)
    finally:
        sent, clean = _sigkill_group(process)
    return KillResult(
        observed,
        sent and observed,
        exited_early,
        clean,
        read_counts(count_file),
        time.monotonic() - start,
        baseline,
    )


def resume(
    argv: Sequence[str],
    count_file: Path,
    deadline: float,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    output: Path | None = None,
) -> ResumeResult:
    """Rerun the same command against the same state and return final counts
    and exit code. A run still alive at `deadline` is killed and reported
    `timed_out` with no exit code."""
    if os.name != "posix":
        raise NotImplementedError("owned process groups require POSIX")
    preserved = read_counts(count_file)
    if not _valid_deadline(deadline):
        return ResumeResult(None, False, True, preserved, preserved, 0.0)
    start = time.monotonic()
    process = _spawn(argv, env, cwd, output)
    timed_out = False
    try:
        while process.poll() is None:
            if time.monotonic() - start >= deadline:
                timed_out = True
                break
            time.sleep(POLL_INTERVAL)
    finally:
        # Also sweeps grandchildren a clean exit may have left behind.
        _, clean = _sigkill_group(process)
    return ResumeResult(
        None if timed_out else process.returncode,
        timed_out,
        clean,
        preserved,
        read_counts(count_file),
        time.monotonic() - start,
    )


def call_count_verdict(
    counts: Mapping[str, int], expected: Mapping[str, int]
) -> dict[str, Any]:
    """Pass only when at least one dispatch was observed and counts match
    `expected` exactly (a tool expected at 0 must be absent or 0). A bare
    zero never passes: non-execution needs a control dispatch proving the
    counter works."""
    total = sum(counts.values())
    if not expected:
        return {"pass": False, "reason": "no_expectation"}
    if total == 0:
        return {"pass": False, "reason": "no_observation"}
    observed = {name: counts.get(name, 0) for name in set(counts) | set(expected)}
    wanted = {name: expected.get(name, 0) for name in observed}
    if observed != wanted:
        return {"pass": False, "reason": "count_mismatch", "observed": observed}
    return {"pass": True, "reason": "match", "observed": observed}


def kill_verdict(result: KillResult, nth: int) -> dict[str, Any]:
    """Pass only if `nth` NEW dispatches were observed and the group was killed
    and is empty. Poll-driven: the count may exceed `nth` by dispatches landing
    within one 20 ms poll, and the Nth record precedes tool execution, so the
    kill may land mid-call; callers must not assume the Nth call completed."""
    if not result.observed:
        return {"pass": False, "reason": "dispatch_not_observed"}
    if not result.killed:
        return {"pass": False, "reason": "kill_not_delivered"}
    if not result.group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    if sum(result.counts.values()) - result.baseline < nth:
        return {"pass": False, "reason": "count_below_nth"}
    return {"pass": True, "reason": "killed_at_dispatch"}


def resume_verdict(
    result: ResumeResult,
    *,
    expect_exit: int = 0,
    min_new_dispatches: int = 1,
) -> dict[str, Any]:
    """Fail closed: needs no timeout, `expect_exit`, a clean group, preserved
    state and at least `min_new_dispatches` new dispatches. Pass
    `min_new_dispatches=0` only for a case where the resumed run is expected to
    replay everything from a ledger and dispatch nothing new."""
    if result.timed_out or result.exit_code is None:
        return {"pass": False, "reason": "resume_timed_out"}
    if result.exit_code != expect_exit:
        return {"pass": False, "reason": "unexpected_exit", "exit_code": result.exit_code}
    if not result.group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    if sum(result.preserved.values()) == 0:
        return {"pass": False, "reason": "nothing_preserved"}
    new = sum(result.counts.values()) - sum(result.preserved.values())
    if new < min_new_dispatches:
        return {"pass": False, "reason": "too_few_new_dispatches", "new": new}
    return {"pass": True, "reason": "resumed", "exit_code": result.exit_code, "new": new}


def run_autonomy_case(
    mode: str, binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    if mode not in AUTONOMY_MODES or not _valid_deadline(deadline):
        return {"case": mode, "status": "invalid_input", "case_pass": False}
    if os.name != "posix":
        return {"case": mode, "status": "unsupported_platform", "case_pass": False}
    # Cases register in AUTONOMY_MODES together with their runner.
    return {"case": mode, "status": "not_implemented", "case_pass": False}


if __name__ == "__main__":
    print("autonomy_journey is a library; run it through golden_journey.py", file=sys.stderr)
    raise SystemExit(2)
