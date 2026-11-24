"""Autonomy journey harness (HORO-2609, MVP 5.0): kill-and-resume plus per-call
dispatch counting against a built binary and the loopback scripted provider.

Later golden cases (crash_resume, scheduled_crash_resume, exit_no_orphans,
retry_budget_shared, cost_budget_stop, scheduled_policy_deny) compose the
helpers here. Everything is bounded by a caller deadline and fails closed: a
verdict can only pass on an observed dispatch. Pure builders and verdicts need
no binary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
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


# --- crash_resume (HORO-2612) -------------------------------------------------

CR_TOOL = "fixture__echo"
CR_CALLS = (("gj_cr_a", "alpha"), ("gj_cr_b", "bravo"), ("gj_cr_c", "charlie"))
CR_FINAL = "CRASH_RESUME_FINAL"
# The name the counting fixture records for the planned tool.
CR_TOOL_DISPATCH = "echo"
CR_PROMPT = "Run the three synthetic echo steps in order, then finish."
# Fragments of the notices the agent loop hands the model for a skipped call
# (progress_ledger.rs ALREADY_EXECUTED_NOTICE / OUTCOME_UNKNOWN_NOTICE).
LEDGER_NOTICE_FRAGMENTS = (
    "already ran in an earlier attempt",
    "started in an earlier attempt that stopped before it finished",
)


def scripted_reply(
    body: Mapping[str, Any],
    plan: Sequence[tuple[Any, ...]],
    final: str,
    tool: str = CR_TOOL,
) -> dict[str, Any]:
    """Next provider message: the Nth planned tool call after N tool results,
    then `final`. Stateless, so a rerun with a fresh history replays the plan
    and relies on the agent's ledger, not on the provider, to avoid repeats."""
    messages = body.get("messages", [])
    done = sum(
        1 for m in messages if isinstance(m, dict) and m.get("role") == "tool"
    )
    if done < len(plan):
        entry = plan[done]
        # (call_id, text) calls `tool` with {"text": text}; a three-part entry
        # (call_id, tool_name, arguments) names its own tool and arguments.
        if len(entry) == 3:
            call_id, call_tool, call_args = entry
        else:
            call_id, text = entry
            call_tool, call_args = tool, {"text": text}
        message: dict[str, Any] = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": call_tool, "arguments": json.dumps(call_args)},
                }
            ],
        }
        finish = "tool_calls"
    else:
        message = {"role": "assistant", "content": final}
        finish = "stop"
    return {
        "id": "synthetic",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }


def usage_response_bytes(
    reply: dict[str, Any], streaming: bool, prompt_tokens: int | None
) -> tuple[bytes, str]:
    """`base.response_bytes` plus an OpenAI-style `usage` block when asked."""
    if prompt_tokens is None:
        return base.response_bytes(reply, streaming)
    usage = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": 0,
        "total_tokens": prompt_tokens,
    }
    if not streaming:
        return base.response_bytes({**reply, "usage": usage}, False)
    payload, kind = base.response_bytes(reply, True)
    tail = ("data: " + json.dumps({"choices": [], "usage": usage}) + "\n\n").encode()
    return payload.replace(b"data: [DONE]\n\n", tail + b"data: [DONE]\n\n"), kind


def ledger_notices_in(body: Mapping[str, Any]) -> int:
    """How many tool results in a provider request are ledger skip notices."""
    count = 0
    for m in body.get("messages", []):
        if isinstance(m, dict) and m.get("role") == "tool":
            content = m.get("content")
            if isinstance(content, str) and any(
                fragment in content for fragment in LEDGER_NOTICE_FRAGMENTS
            ):
                count += 1
    return count


@dataclass
class ScriptedProvider:
    """Loopback chat-completions server that replays a fixed tool-call plan."""

    plan: Sequence[tuple[Any, ...]]
    final: str
    # Hold the reply once this many tool results are in, so a kill can land
    # between two planned calls instead of racing past all of them.
    slow_after_results: int | None = None
    slow_seconds: float = 1.0
    # Answer every completion with this HTTP status instead of a reply.
    fail_status: int | None = None
    # Report this many prompt tokens of usage with every reply.
    usage_prompt_tokens: int | None = None
    requests: int = 0
    max_notices: int = 0
    bad_request: bool = False
    lock: Any = field(default_factory=threading.Lock)

    def start(self) -> tuple[HTTPServer, threading.Thread]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(2)

            def log_message(self, _format: str, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                self._send(b'{"data":[]}', "application/json")

            def do_POST(self) -> None:
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= size <= base.MAX_REQUEST_BYTES:
                        raise ValueError
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict) or not isinstance(
                        body.get("messages"), list
                    ):
                        raise ValueError
                    with owner.lock:
                        owner.requests += 1
                        owner.max_notices = max(owner.max_notices, ledger_notices_in(body))
                    if owner.fail_status is not None:
                        self.send_response(owner.fail_status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "2")
                        self.end_headers()
                        self.wfile.write(b"{}")
                        return
                    if owner.slow_after_results is not None and sum(
                        1
                        for m in body["messages"]
                        if isinstance(m, dict) and m.get("role") == "tool"
                    ) == owner.slow_after_results:
                        time.sleep(owner.slow_seconds)
                    payload, kind = usage_response_bytes(
                        scripted_reply(body, owner.plan, owner.final),
                        bool(body.get("stream")),
                        owner.usage_prompt_tokens,
                    )
                    self._send(payload, kind)
                except (ValueError, TypeError, OSError, RecursionError):
                    owner.bad_request = True
                    self.close_connection = True

            def _send(self, payload: bytes, content_type: str) -> None:
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    self.close_connection = True

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        return server, thread


def render_autonomy_config(
    root: Path,
    server_port: int,
    fixture_argv: Sequence[str],
    max_iterations: int,
    *,
    tree_cap: int | None = None,
    scheduler_retries: int | None = None,
    backoff_ms: int = 50,
    risk_level: str = "supervised",
    daily_limit_usd: float | None = None,
    price_per_million: float | None = None,
    allowed_tools: Sequence[str] | None = None,
    extra_toml: str = "",
    risk_extra: str = "",
    auto_approve: Sequence[str] | None = None,
) -> str:
    quote = json.dumps
    tools = list(allowed_tools) if allowed_tools is not None else [CR_TOOL]
    return f"""schema_version = 3
[providers.models.custom.fixture]
uri = {quote(f"http://127.0.0.1:{server_port}/v1")}
model = "golden"
wire_api = "chat_completions"
native_tools = true
timeout_secs = 5{f"{chr(10)}pricing = {{ golden = {price_per_million} }}" if price_per_million is not None else ""}
[agents.golden]
model_provider = "custom.fixture"
risk_profile = "golden"
runtime_profile = "golden"
mcp_bundles = ["local_fixture"]
[agents.golden.workspace]
path = {quote(str(root / "workspace"))}
[agents.golden.memory]
backend = "none"
[runtime_profiles.golden]
agentic = true
max_tool_iterations = {max_iterations}
parallel_tools = false{f"{chr(10)}max_execution_tree_iterations = {tree_cap}" if tree_cap is not None else ""}
[risk_profiles.golden]
level = {quote(risk_level)}
workspace_only = true
allowed_tools = {quote(tools)}
auto_approve = {quote(list(auto_approve) if auto_approve is not None else tools)}
{risk_extra}[mcp]
enabled = true
[[mcp.servers]]
name = "fixture"
transport = "stdio"
command = {quote(fixture_argv[0])}
args = {quote(list(fixture_argv[1:]))}
tool_timeout_secs = 5
[mcp_bundles.local_fixture]
servers = ["fixture"]
{f"[cost]{chr(10)}enabled = true{chr(10)}daily_limit_usd = {daily_limit_usd}{chr(10)}" if daily_limit_usd is not None else ""}[reliability]
provider_retries = 0{f"{chr(10)}scheduler_retries = {scheduler_retries}{chr(10)}provider_backoff_ms = {backoff_ms}" if scheduler_retries is not None else ""}
{extra_toml}"""


def agent_argv(binary: Path, root: Path, ledger: Path) -> list[str]:
    return [
        str(binary),
        "--config-dir",
        str(root / "config"),
        "agent",
        "--agent",
        "golden",
        "--message",
        CR_PROMPT,
        "--progress-ledger",
        str(ledger),
    ]


def crash_resume_verdict(
    kill: KillResult,
    resumed: ResumeResult,
    notices: int,
    ledger_left: bool,
    bad_request: bool,
) -> dict[str, Any]:
    """Pass only when the first run was killed with exactly two of the three
    planned calls dispatched, the rerun exited 0 and dispatched exactly one new
    call (so the total is three: nothing repeated, nothing lost), the model was
    shown a ledger notice and the successful rerun removed the ledger. A repeat
    of either finished call would make the total four or more."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    killed = kill_verdict(kill, 2)
    if not killed["pass"]:
        return {"pass": False, "reason": "kill_failed", "detail": killed["reason"]}
    if kill.counts.get(CR_TOOL_DISPATCH, 0) != 2:
        return {"pass": False, "reason": "kill_not_between_calls", "observed": dict(kill.counts)}
    resumed_ok = resume_verdict(resumed, min_new_dispatches=1)
    if not resumed_ok["pass"]:
        return {"pass": False, "reason": "resume_failed", "detail": resumed_ok["reason"]}
    if dict(resumed.counts) != {CR_TOOL_DISPATCH: len(CR_CALLS)}:
        return {"pass": False, "reason": "dispatch_mismatch", "observed": dict(resumed.counts)}
    if notices < 1:
        return {"pass": False, "reason": "no_ledger_notice_seen"}
    if ledger_left:
        return {"pass": False, "reason": "ledger_not_removed"}
    return {"pass": True, "reason": "resumed_without_repeating"}


def _log_tail(path: Path, limit: int = 600) -> str:
    try:
        return path.read_bytes()[-limit:].decode("utf-8", "replace")
    except OSError:
        return ""


def run_crash_resume(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    result: dict[str, Any] = {"case": "crash_resume", "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            ledger = root / "progress.ledger"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 6)
            )
            env = base.build_environment(root / "home")
            command = agent_argv(binary, root, ledger)
            kill = kill_after_nth_dispatch(
                command, count_file, 2, deadline, env=env, cwd=root,
                output=root / "run1.log",
            )
            resumed = resume(
                command, count_file, deadline, env=env, cwd=root,
                output=root / "run2.log",
            )
            verdict = crash_resume_verdict(
                kill,
                resumed,
                provider.max_notices,
                ledger.exists(),
                provider.bad_request,
            )
            result = {
                "case": "crash_resume",
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "killed_after": kill.counts,
                "total_dispatches": resumed.counts,
                "resume_exit": resumed.exit_code,
            }
            if not result["case_pass"]:
                # Bounded diagnosis only; the run is synthetic and holds no secrets.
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


# --- scheduled_crash_resume (HORO-2613) ----------------------------------------

SCHEDULE_LEAD_SECONDS = 3.0
ADD_TIMEOUT = 30.0


def cron_add_argv(binary: Path, root: Path, due: datetime) -> list[str]:
    """`cron add-at` for an agent job that becomes due at `due` (UTC)."""
    stamp = due.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        str(binary), "--config-dir", str(root / "config"),
        "cron", "add-at", "--agent", "golden", "--prompt", stamp, CR_PROMPT,
    ]


def run_due_argv(binary: Path, root: Path) -> list[str]:
    return [str(binary), "--config-dir", str(root / "config"), "cron", "run-due"]


def add_due_job(
    binary: Path, root: Path, env: Mapping[str, str], due: datetime
) -> tuple[bool, str]:
    """Create the due agent job; (False, detail) on failure or a hung CLI."""
    try:
        added = subprocess.run(
            cron_add_argv(binary, root, due), env=dict(env), cwd=root,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=ADD_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False, "cron add-at timed out"
    if added.returncode != 0:
        return False, added.stderr[-300:].decode("utf-8", "replace")
    return True, ""


def sample_tree_while_alive(
    process: subprocess.Popen[bytes], inspect: Any
) -> tuple[bool, dict[str, list[str]]]:
    """Inspect the process tree once and report whether the sample counts: it
    only does if the root was still alive both before and after the inspection,
    since a tree that exited meanwhile reads as a clean one."""
    if process.poll() is not None:
        return False, {}
    listeners = inspect(process.pid)
    return process.poll() is None, dict(listeners)


def read_job_outputs(root: Path) -> list[str]:
    """`last_output` of every job in the cron database(s) under `root`, read
    through a read-only SQLite connection. Empty if none can be read."""
    import sqlite3

    outputs: list[str] = []
    for db in sorted(root.glob("**/cron/jobs.db")):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                rows = conn.execute("SELECT last_output FROM cron_jobs").fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            continue
        outputs.extend(str(row[0]) for row in rows if row[0] is not None)
    return outputs


def resume_ledgers(root: Path) -> list[Path]:
    """Scheduled-job resume ledgers still on disk under `root`."""
    return sorted(root.glob("**/cron/resume/*.ledger"))


def run_scheduled_crash_resume(
    binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    case = "scheduled_crash_resume"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 6)
            )
            env = base.build_environment(root / "home")
            due = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_LEAD_SECONDS)
            created, detail = add_due_job(binary, root, env, due)
            if not created:
                result.update(status="setup_failed", detail=detail)
                return result
            # The job is only picked up once its slot has arrived.
            while datetime.now(timezone.utc) < due + timedelta(seconds=1):
                time.sleep(0.1)
            command = run_due_argv(binary, root)
            kill = kill_after_nth_dispatch(
                command, count_file, 2, deadline, env=env, cwd=root,
                output=root / "run1.log",
            )
            ledger_after_kill = len(resume_ledgers(root))
            resumed = resume(
                command, count_file, deadline, env=env, cwd=root,
                output=root / "run2.log",
            )
            verdict = crash_resume_verdict(
                kill, resumed, provider.max_notices,
                bool(resume_ledgers(root)), provider.bad_request,
            )
            if verdict["pass"] and ledger_after_kill != 1:
                verdict = {"pass": False, "reason": "ledger_count_after_kill_not_one",
                           "ledgers": ledger_after_kill}
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "killed_after": kill.counts,
                "total_dispatches": resumed.counts,
                "resume_exit": resumed.exit_code,
                "ledgers_after_kill": ledger_after_kill,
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


# --- scheduled_due (HORO-2611) ---------------------------------------------------


def scheduled_due_verdict(
    *,
    control_seen: bool,
    sampled: bool,
    ledger_seen_mid_run: bool,
    listeners: Mapping[str, Sequence[str]],
    exit_code: int | None,
    timed_out: bool,
    group_clean: bool,
    counts: Mapping[str, int],
    ledger_left: bool,
    bad_request: bool,
) -> dict[str, Any]:
    """Pass only when a packaged `cron run-due` ran the due agent job to
    completion (exit 0, all three planned dispatches), held no listening socket
    while it ran (checked against a positive control, sampled mid-run), left no
    process behind and removed its resume ledger."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    if not control_seen:
        return {"pass": False, "reason": "listener_probe_blind"}
    if not sampled:
        return {"pass": False, "reason": "tree_not_sampled_mid_run"}
    if listeners:
        return {"pass": False, "reason": "listener_found", "listeners": dict(listeners)}
    if not ledger_seen_mid_run:
        return {"pass": False, "reason": "no_ledger_during_run"}
    if timed_out or exit_code is None:
        return {"pass": False, "reason": "run_due_timed_out"}
    if exit_code != 0:
        return {"pass": False, "reason": "unexpected_exit", "exit_code": exit_code}
    if not group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    if dict(counts) != {CR_TOOL_DISPATCH: len(CR_CALLS)}:
        return {"pass": False, "reason": "dispatch_mismatch", "observed": dict(counts)}
    if ledger_left:
        return {"pass": False, "reason": "ledger_not_removed"}
    return {"pass": True, "reason": "due_job_ran_once_without_listener"}


def run_scheduled_due(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    import listener_probe

    case = "scheduled_due"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 6)
            )
            env = base.build_environment(root / "home")
            due = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_LEAD_SECONDS)
            created, detail = add_due_job(binary, root, env, due)
            if not created:
                result.update(status="setup_failed", detail=detail)
                return result
            while datetime.now(timezone.utc) < due + timedelta(seconds=1):
                time.sleep(0.1)
            control_seen = listener_probe.positive_control()
            start = time.monotonic()
            process = _spawn(run_due_argv(binary, root), env, root, root / "run.log")
            sampled, listeners, timed_out = False, {}, False
            ledger_seen_mid_run = False
            try:
                while process.poll() is None:
                    if time.monotonic() - start >= deadline:
                        timed_out = True
                        break
                    if not sampled and len(read_dispatches(count_file)) >= 2:
                        # The provider holds its next reply, so the tree is
                        # alive and mid-job while it is inspected.
                        ledger_seen_mid_run = bool(resume_ledgers(root))
                        sampled, listeners = sample_tree_while_alive(
                            process, listener_probe.inspect_tree
                        )
                    time.sleep(POLL_INTERVAL)
            finally:
                _, clean = _sigkill_group(process)
            verdict = scheduled_due_verdict(
                control_seen=control_seen,
                sampled=sampled,
                ledger_seen_mid_run=ledger_seen_mid_run,
                listeners=listeners,
                exit_code=None if timed_out else process.returncode,
                timed_out=timed_out,
                group_clean=clean,
                counts=read_counts(count_file),
                ledger_left=bool(resume_ledgers(root)),
                bad_request=provider.bad_request,
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "total_dispatches": read_counts(count_file),
                "exit_code": None if timed_out else process.returncode,
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {"run.log": _log_tail(root / "run.log")}
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result


# --- scheduled_concurrent_once (HORO-2611) ---------------------------------------

RUN_DUE_DONE_TEXT = "Ran all overdue cron jobs"  # locales/en cli-cron-run-due-done
RUN_DUE_BUSY_TEXT = "Another cron run-due is already active; nothing was run"


def concurrent_once_verdict(
    *,
    exit_codes: Sequence[int | None],
    outputs: Sequence[str],
    group_clean: bool,
    counts: Mapping[str, int],
    ledger_left: bool,
    bad_request: bool,
) -> dict[str, Any]:
    """Pass only when two simultaneous `cron run-due` runners both exited 0, one
    ran the due job (three dispatches in total, not six) and the other was
    refused by the lock without running anything."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    if len(exit_codes) != 2 or any(code != 0 for code in exit_codes):
        return {"pass": False, "reason": "unexpected_exit", "exit_codes": list(exit_codes)}
    if not group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    ran = sum(RUN_DUE_DONE_TEXT in text for text in outputs)
    refused = sum(RUN_DUE_BUSY_TEXT in text for text in outputs)
    if (ran, refused) != (1, 1):
        return {"pass": False, "reason": "not_one_runner_and_one_refusal",
                "ran": ran, "refused": refused}
    if dict(counts) != {CR_TOOL_DISPATCH: len(CR_CALLS)}:
        return {"pass": False, "reason": "dispatch_mismatch", "observed": dict(counts)}
    if ledger_left:
        return {"pass": False, "reason": "ledger_not_removed"}
    return {"pass": True, "reason": "exactly_one_runner_executed"}


def run_scheduled_concurrent_once(
    binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    case = "scheduled_concurrent_once"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 6)
            )
            env = base.build_environment(root / "home")
            due = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_LEAD_SECONDS)
            created, detail = add_due_job(binary, root, env, due)
            if not created:
                result.update(status="setup_failed", detail=detail)
                return result
            while datetime.now(timezone.utc) < due + timedelta(seconds=1):
                time.sleep(0.1)
            start = time.monotonic()
            processes = [
                _spawn(run_due_argv(binary, root), env, root, root / f"run{i}.log")
                for i in (1, 2)
            ]
            timed_out = False
            try:
                while any(p.poll() is None for p in processes):
                    if time.monotonic() - start >= deadline:
                        timed_out = True
                        break
                    time.sleep(POLL_INTERVAL)
            finally:
                clean = all([_sigkill_group(p)[1] for p in processes])
            exit_codes = [None if timed_out else p.returncode for p in processes]
            outputs = [_log_tail(root / f"run{i}.log", 2000) for i in (1, 2)]
            verdict = concurrent_once_verdict(
                exit_codes=exit_codes,
                outputs=outputs,
                group_clean=clean,
                counts=read_counts(count_file),
                ledger_left=bool(resume_ledgers(root)),
                bad_request=provider.bad_request,
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "total_dispatches": read_counts(count_file),
                "exit_codes": exit_codes,
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {f"run{i}.log": outputs[i - 1][-600:] for i in (1, 2)}
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result


# --- retry_budget_shared (HORO-2611/LA5-4) -----------------------------------------

RETRY_TREE_CAP = 2
RETRY_ALLOWED = 3  # scheduler_retries: four attempts without a shared budget
# The scheduler sleeps max(provider_backoff_ms, 200) ms before a retry, so two
# requests from two attempts take at least this long; two requests inside one
# attempt would not.
RETRY_MIN_ELAPSED = 0.2


def retry_budget_verdict(
    *,
    provider_requests: int,
    exit_code: int | None,
    timed_out: bool,
    group_clean: bool,
    counts: Mapping[str, int],
    elapsed: float,
) -> dict[str, Any]:
    """Pass only when a due job whose provider always fails spent exactly the
    execution-tree cap across all of its retries. Unshared retries would show
    `RETRY_ALLOWED + 1` requests; fewer than the cap means the path never ran."""
    if timed_out or exit_code is None:
        return {"pass": False, "reason": "run_due_timed_out"}
    if exit_code != 0:
        return {"pass": False, "reason": "unexpected_exit", "exit_code": exit_code}
    if not group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    if sum(counts.values()) != 0:
        return {"pass": False, "reason": "unexpected_tool_dispatch", "observed": dict(counts)}
    if provider_requests < RETRY_TREE_CAP:
        return {"pass": False, "reason": "job_did_not_reach_provider",
                "requests": provider_requests}
    if provider_requests != RETRY_TREE_CAP:
        return {"pass": False, "reason": "retries_multiplied_the_cap",
                "requests": provider_requests}
    if elapsed < RETRY_MIN_ELAPSED:
        return {"pass": False, "reason": "no_retry_backoff_observed", "elapsed": round(elapsed, 2)}
    return {"pass": True, "reason": "retries_spent_one_shared_cap"}


def run_retry_budget_shared(
    binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    case = "retry_budget_shared"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, fail_status=500)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(
                    root, server.server_port, argv, 6,
                    tree_cap=RETRY_TREE_CAP, scheduler_retries=RETRY_ALLOWED,
                )
            )
            env = base.build_environment(root / "home")
            due = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_LEAD_SECONDS)
            created, detail = add_due_job(binary, root, env, due)
            if not created:
                result.update(status="setup_failed", detail=detail)
                return result
            while datetime.now(timezone.utc) < due + timedelta(seconds=1):
                time.sleep(0.1)
            ran = resume(
                run_due_argv(binary, root), count_file, deadline, env=env, cwd=root,
                output=root / "run.log",
            )
            verdict = retry_budget_verdict(
                provider_requests=provider.requests,
                exit_code=ran.exit_code,
                timed_out=ran.timed_out,
                group_clean=ran.group_clean,
                counts=ran.counts,
                elapsed=ran.elapsed,
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "provider_requests": provider.requests,
                "exit_code": ran.exit_code,
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {"run.log": _log_tail(root / "run.log")}
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result


# --- scheduled_policy_deny (HORO-2611/LA5-4) -----------------------------------------

# scheduler.rs run_agent_job_inner: "blocked by security policy: autonomy is read-only"
POLICY_BLOCK_PREFIX = "blocked by security policy:"
DENY_BACKOFF_MS = 2000
DENY_RETRIES = 3
DENY_ELAPSED_LIMIT = 4.0  # a retry sleeps DENY_BACKOFF_MS before each attempt


def policy_deny_verdict(
    *,
    exit_code: int | None,
    timed_out: bool,
    group_clean: bool,
    elapsed: float,
    provider_requests: int,
    counts: Mapping[str, int],
    list_output: str,
    job_outputs: Sequence[str],
) -> dict[str, Any]:
    """Pass only when a due job under a read-only profile was attempted and
    refused by the security policy: the job's recorded output is the policy
    block (not merely some failure), `cron list` shows an error, nothing
    reached the provider or the tool, and no retry was attempted."""
    if timed_out or exit_code is None:
        return {"pass": False, "reason": "run_due_timed_out"}
    if exit_code != 0:
        return {"pass": False, "reason": "unexpected_exit", "exit_code": exit_code}
    if not group_clean:
        return {"pass": False, "reason": "group_not_clean"}
    if "(error)" not in list_output:
        return {"pass": False, "reason": "job_did_not_run_and_fail"}
    if not any(
        text.startswith(POLICY_BLOCK_PREFIX) and "read-only" in text for text in job_outputs
    ):
        return {"pass": False, "reason": "failure_was_not_the_read_only_policy_block",
                "outputs": [text[:120] for text in job_outputs]}
    if provider_requests != 0 or sum(counts.values()) != 0:
        return {"pass": False, "reason": "denied_job_reached_provider_or_tool",
                "requests": provider_requests, "dispatches": dict(counts)}
    if elapsed >= DENY_ELAPSED_LIMIT:
        return {"pass": False, "reason": "denial_was_retried", "elapsed": round(elapsed, 2)}
    return {"pass": True, "reason": "denied_once_without_retry"}


def run_scheduled_policy_deny(
    binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    case = "scheduled_policy_deny"
    result: dict[str, Any] = {"case": case, "status": "runner_error", "case_pass": False}
    provider = ScriptedProvider(CR_CALLS, CR_FINAL)
    server = thread = None
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            server, thread = provider.start()
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(
                    root, server.server_port, argv, 6,
                    scheduler_retries=DENY_RETRIES, backoff_ms=DENY_BACKOFF_MS,
                    risk_level="readonly",
                )
            )
            env = base.build_environment(root / "home")
            due = datetime.now(timezone.utc) + timedelta(seconds=SCHEDULE_LEAD_SECONDS)
            created, detail = add_due_job(binary, root, env, due)
            if not created:
                result.update(status="setup_failed", detail=detail)
                return result
            while datetime.now(timezone.utc) < due + timedelta(seconds=1):
                time.sleep(0.1)
            ran = resume(
                run_due_argv(binary, root), count_file, deadline, env=env, cwd=root,
                output=root / "run.log",
            )
            try:
                listed = subprocess.run(
                    [str(binary), "--config-dir", str(root / "config"), "cron", "list"],
                    env=env, cwd=root, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=ADD_TIMEOUT,
                ).stdout
            except subprocess.TimeoutExpired:
                listed = ""
            verdict = policy_deny_verdict(
                exit_code=ran.exit_code,
                timed_out=ran.timed_out,
                group_clean=ran.group_clean,
                elapsed=ran.elapsed,
                provider_requests=provider.requests,
                counts=ran.counts,
                list_output=listed,
                job_outputs=read_job_outputs(root),
            )
            result = {
                "case": case,
                "status": "completed",
                "case_pass": bool(verdict["pass"]),
                "verdict": verdict,
                "provider_requests": provider.requests,
                "elapsed": round(ran.elapsed, 2),
            }
            if not result["case_pass"]:
                result["run_log_tails"] = {"run.log": _log_tail(root / "run.log")}
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
    return result


# --- cost_budget_stop (HORO-2615) --------------------------------------------------

COST_PROMPT_TOKENS = 10_000
COST_PRICE_PER_MILLION = 1000.0  # one reply costs $10
COST_TINY_LIMIT_USD = 0.001
COST_ROOMY_LIMIT_USD = 1000.0
COST_STOP_TEXT = "Budget exceeded"


def cost_stop_verdict(
    *,
    control: Mapping[str, Any],
    stopped: Mapping[str, Any],
    bad_request: bool,
) -> dict[str, Any]:
    """Pass only when the same job, priced the same, ran to completion under a
    roomy daily limit (the control: exit 0, all four provider requests, three
    dispatches) and stopped under a tiny one: non-zero exit, a budget message,
    exactly one provider request and one dispatch (no call after the limit was
    crossed) and a clean process group."""
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    for label, run in (("control", control), ("stopped", stopped)):
        if run.get("timed_out") or run.get("exit_code") is None:
            return {"pass": False, "reason": f"{label}_timed_out"}
        if not run.get("group_clean"):
            return {"pass": False, "reason": f"{label}_group_not_clean"}
    if control["exit_code"] != 0 or control["requests"] != len(CR_CALLS) + 1:
        return {"pass": False, "reason": "control_did_not_complete",
                "exit_code": control["exit_code"], "requests": control["requests"]}
    if control["counts"] != {CR_TOOL_DISPATCH: len(CR_CALLS)}:
        return {"pass": False, "reason": "control_dispatch_mismatch",
                "observed": dict(control["counts"])}
    if stopped["exit_code"] == 0:
        return {"pass": False, "reason": "limit_did_not_stop_the_run"}
    if COST_STOP_TEXT not in stopped.get("output", ""):
        return {"pass": False, "reason": "no_budget_message"}
    if stopped["requests"] != 1:
        return {"pass": False, "reason": "provider_called_after_limit",
                "requests": stopped["requests"]}
    if stopped["counts"] != {CR_TOOL_DISPATCH: 1}:
        return {"pass": False, "reason": "stopped_dispatch_mismatch",
                "observed": dict(stopped["counts"])}
    return {"pass": True, "reason": "limit_stopped_the_run_after_one_priced_reply"}


def _cost_run(
    binary: Path, fixture: Path, deadline: float, daily_limit_usd: float
) -> tuple[dict[str, Any], bool]:
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, usage_prompt_tokens=COST_PROMPT_TOKENS)
    server, thread = provider.start()
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(
                    root, server.server_port, argv, 6,
                    daily_limit_usd=daily_limit_usd,
                    price_per_million=COST_PRICE_PER_MILLION,
                )
            )
            command = agent_argv(binary, root, root / "progress.ledger")[:-2]
            ran = resume(
                command, count_file, deadline, env=base.build_environment(root / "home"),
                cwd=root, output=root / "run.log",
            )
            return {
                "exit_code": ran.exit_code,
                "timed_out": ran.timed_out,
                "group_clean": ran.group_clean,
                "requests": provider.requests,
                "counts": ran.counts,
                "output": _log_tail(root / "run.log", 2000),
            }, provider.bad_request
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_cost_budget_stop(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    case = "cost_budget_stop"
    control, bad_a = _cost_run(binary, fixture, deadline, COST_ROOMY_LIMIT_USD)
    stopped, bad_b = _cost_run(binary, fixture, deadline, COST_TINY_LIMIT_USD)
    verdict = cost_stop_verdict(control=control, stopped=stopped, bad_request=bad_a or bad_b)
    result: dict[str, Any] = {
        "case": case,
        "status": "completed",
        "case_pass": bool(verdict["pass"]),
        "verdict": verdict,
        "control": {k: control[k] for k in ("exit_code", "requests", "counts")},
        "stopped": {k: stopped[k] for k in ("exit_code", "requests", "counts")},
    }
    if not result["case_pass"]:
        result["stopped_output_tail"] = stopped.get("output", "")[-600:]
    return result


# --- exit_no_orphans (HORO-2614, process-orphan half only) --------------------------

EXIT_GRACE_SECONDS = 3.0


def exit_no_orphans_verdict(
    *,
    clean_exit: Mapping[str, Any],
    terminated: Mapping[str, Any],
) -> dict[str, Any]:
    """Pass only when the agent leaves no process behind on its own, with no
    group kill from the harness: after a normal exit 0 (the control, three
    dispatches) and after SIGTERM delivered mid-run (the agent must exit and its
    MCP child must be gone within the grace period). Only the leader's own
    process group is inspected, and background delegate tasks are not
    exercised here; see the gate doc."""
    for label, run in (("normal_exit", clean_exit), ("sigterm", terminated)):
        if not run.get("exited"):
            return {"pass": False, "reason": f"{label}_agent_did_not_exit"}
        if run.get("leftover"):
            return {"pass": False, "reason": f"{label}_left_processes", "leftover": run["leftover"]}
    if clean_exit.get("exit_code") != 0 or clean_exit.get("counts") != {
        CR_TOOL_DISPATCH: len(CR_CALLS)
    }:
        return {"pass": False, "reason": "control_did_not_complete",
                "exit_code": clean_exit.get("exit_code"), "counts": dict(clean_exit.get("counts", {}))}
    if terminated.get("counts", {}).get(CR_TOOL_DISPATCH, 0) < 2:
        return {"pass": False, "reason": "sigterm_not_mid_run", "counts": dict(terminated.get("counts", {}))}
    if not terminated.get("signalled"):
        return {"pass": False, "reason": "sigterm_not_delivered"}
    if terminated.get("exit_code") != -signal.SIGTERM:
        return {"pass": False, "reason": "agent_did_not_die_of_sigterm",
                "exit_code": terminated.get("exit_code")}
    return {"pass": True, "reason": "no_orphans_after_exit_or_sigterm"}


ENUMERATION_FAILED = "<group enumeration failed>"


def _wait_group_empty(pgid: int, grace: float) -> list[str]:
    """Names of processes still alive in group `pgid` after up to `grace`
    seconds. An empty list means the group was enumerated and found empty; a
    group that could not be enumerated at the deadline is reported as
    `[ENUMERATION_FAILED]`, never as empty."""
    end = time.monotonic() + grace
    while True:
        members = base.live_group_members(pgid)
        if members == []:
            return []
        if time.monotonic() >= end:
            return [ENUMERATION_FAILED] if members is None else [name for _, name in members]
        time.sleep(POLL_INTERVAL)


def _exit_no_orphans_run(
    binary: Path, fixture: Path, deadline: float, *, sigterm_after: int | None
) -> tuple[dict[str, Any], bool]:
    provider = ScriptedProvider(CR_CALLS, CR_FINAL, slow_after_results=2, slow_seconds=3.0)
    server, thread = provider.start()
    try:
        with tempfile.TemporaryDirectory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            count_file = root / "dispatches.log"
            argv = counting_fixture_argv(sys.executable, fixture, count_file)
            (root / "config/config.toml").write_text(
                render_autonomy_config(root, server.server_port, argv, 6)
            )
            command = agent_argv(binary, root, root / "progress.ledger")[:-2]
            start = time.monotonic()
            process = _spawn(
                command, base.build_environment(root / "home"), root, root / "run.log"
            )
            exited = signalled = False
            try:
                while time.monotonic() - start < deadline:
                    if (
                        sigterm_after is not None
                        and len(read_dispatches(count_file)) >= sigterm_after
                        and process.poll() is None
                    ):
                        os.kill(process.pid, signal.SIGTERM)  # the leader only
                        signalled = True
                        sigterm_after = None
                    if process.poll() is not None:
                        exited = True
                        break
                    time.sleep(POLL_INTERVAL)
                # Nothing but the agent's own cleanup may remove its children.
                leftover = _wait_group_empty(process.pid, EXIT_GRACE_SECONDS) if exited else []
            finally:
                _sigkill_group(process)
            return {
                "exited": exited,
                "exit_code": process.returncode if exited else None,
                "signalled": signalled,
                "leftover": leftover,
                "counts": read_counts(count_file),
            }, provider.bad_request
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_exit_no_orphans(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    case = "exit_no_orphans"
    clean, bad_a = _exit_no_orphans_run(binary, fixture, deadline, sigterm_after=None)
    terminated, bad_b = _exit_no_orphans_run(binary, fixture, deadline, sigterm_after=2)
    verdict = exit_no_orphans_verdict(clean_exit=clean, terminated=terminated)
    if bad_a or bad_b:
        verdict = {"pass": False, "reason": "bad_provider_request"}
    return {
        "case": case,
        "status": "completed",
        "case_pass": bool(verdict["pass"]),
        "verdict": verdict,
        "normal_exit": clean,
        "sigterm": terminated,
        "background_tasks": "NOT_VERIFIED",
    }


def run_autonomy_case(
    mode: str, binary: Path, fixture: Path, deadline: float
) -> dict[str, Any]:
    if mode not in AUTONOMY_MODES or not _valid_deadline(deadline):
        return {"case": mode, "status": "invalid_input", "case_pass": False}
    if os.name != "posix":
        return {"case": mode, "status": "unsupported_platform", "case_pass": False}
    if mode == "crash_resume":
        return run_crash_resume(binary, fixture, deadline)
    if mode == "scheduled_crash_resume":
        return run_scheduled_crash_resume(binary, fixture, deadline)
    if mode == "scheduled_due":
        return run_scheduled_due(binary, fixture, deadline)
    if mode == "scheduled_concurrent_once":
        return run_scheduled_concurrent_once(binary, fixture, deadline)
    if mode == "retry_budget_shared":
        return run_retry_budget_shared(binary, fixture, deadline)
    if mode == "scheduled_policy_deny":
        return run_scheduled_policy_deny(binary, fixture, deadline)
    if mode == "cost_budget_stop":
        return run_cost_budget_stop(binary, fixture, deadline)
    if mode == "exit_no_orphans":
        return run_exit_no_orphans(binary, fixture, deadline)
    if mode in ("budget_resume", "concurrent_resume"):
        import budget_resume_journey  # circular at import time

        runner = (
            budget_resume_journey.run_budget_resume
            if mode == "budget_resume"
            else budget_resume_journey.run_concurrent_resume
        )
        return runner(binary, fixture, deadline)
    if mode == "background_no_orphans":
        import background_orphans_journey  # circular at import time

        return background_orphans_journey.run_background_no_orphans(binary, fixture, deadline)
    if mode == "scheduled_tool_deny":
        from tool_deny_journey import run_scheduled_tool_deny  # circular at import time

        return run_scheduled_tool_deny(binary, fixture, deadline)
    # Cases register in AUTONOMY_MODES together with their runner.
    return {"case": mode, "status": "not_implemented", "case_pass": False}


if __name__ == "__main__":
    print("autonomy_journey is a library; run it through golden_journey.py", file=sys.stderr)
    raise SystemExit(2)
