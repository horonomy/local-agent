"""Delegated background work stops with its parent (MVP 5.0 N1).

A parent agent starts a background delegate whose worker runs a long `sleep`
with a unique duration. The parent is then ended three ways: it finishes
normally, it is sent SIGTERM, and it is killed with SIGKILL (no cleanup code can
run). Pass only when, after each:
- the unique `sleep` process was seen alive first (so the premise held) and is
  gone within a grace period, wherever in the process tree it was started
  (it is found by its command line, not by process group, because shell
  children start their own session);
- no task record is left `running` for an owner process that no longer exists.

Fail closed: a premise that cannot be established (the sleep never started, the
database cannot be read) is a failure, never a pass.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping

import golden_journey as base
from fixture_dir import fixture_directory
from autonomy_journey import POLL_INTERVAL, _log_tail, _sigkill_group, _spawn

VARIANTS = ("normal_exit", "sigterm", "sigkill", "backgrounded_sigterm", "backgrounded_sigkill")
# The worker backgrounds its sleep, so the shell command returns at once and the
# sleep is left running in the group: nothing is waiting on it any more.
BACKGROUNDED = {"backgrounded_sigterm", "backgrounded_sigkill"}
MARKER_SECONDS = "31337"  # unique `sleep` duration the worker runs
WORKER_PROMPT = "WORKER_TASK run the long synthetic step"
PARENT_PROMPT = "PARENT_TASK start the background worker, then wrap up."
SEE_DEADLINE = 25.0
GRACE_SECONDS = 12.0
PARENT_HOLD_SECONDS = {
    "normal_exit": 4.0, "sigterm": 30.0, "sigkill": 30.0,
    "backgrounded_sigterm": 30.0, "backgrounded_sigkill": 30.0,
}


def marker_pids() -> list[int] | None:
    """Pids whose command line is the unique sleep, or None if unknowable."""
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    found = []
    for line in out.stdout.splitlines():
        pid_text, _, command = line.strip().partition(" ")
        # The shell tool may quote or escape the command, so the duration and the
        # word `sleep` are matched separately.
        if (
            MARKER_SECONDS in command
            and "sleep" in command
            and "ps -axo" not in command
            and pid_text.isdigit()
        ):
            if int(pid_text) != os.getpid():
                found.append(int(pid_text))
    return found


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_task_rows(root: Path) -> list[tuple[str, int]] | None:
    """(status, owner_pid) for every task row, or None if unreadable."""
    for db in root.rglob("control_plane.db"):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                return [
                    (str(status), int(pid))
                    for status, pid in conn.execute("SELECT status, owner_pid FROM tasks")
                ]
            finally:
                conn.close()
        except sqlite3.Error:
            return None
    return []


def background_orphans_verdict(
    *,
    variant: str,
    seen_alive: bool,
    survivors: list[int] | None,
    rows: list[tuple[str, int]] | None,
    owner_pid: int,
    enumeration_failed: bool,
    bad_request: bool,
) -> dict[str, Any]:
    if bad_request:
        return {"pass": False, "reason": "bad_provider_request"}
    if enumeration_failed or survivors is None:
        return {"pass": False, "reason": "process_enumeration_failed"}
    if not seen_alive:
        return {"pass": False, "reason": "premise_failed_worker_sleep_never_started"}
    if survivors:
        return {"pass": False, "reason": "background_work_outlived_its_parent",
                "variant": variant, "pids": survivors}
    if rows is None:
        return {"pass": False, "reason": "task_store_unreadable"}
    if not rows:
        return {"pass": False, "reason": "premise_failed_no_task_record_was_written"}
    stale = [
        (status, pid)
        for status, pid in rows
        if status == "running" and (pid == owner_pid or not pid_alive(pid))
    ]
    if stale:
        return {"pass": False, "reason": "task_record_left_running",
                "variant": variant, "rows": stale}
    return {"pass": True, "reason": "work_and_records_ended_with_the_parent",
            "variant": variant}


@dataclass
class TwoAgentProvider:
    """Loopback provider for a parent agent and its delegated worker."""

    parent_hold: float
    worker_command: str = f"sleep {MARKER_SECONDS}"
    requests: int = 0
    bad_request: bool = False
    lock: Any = field(default_factory=threading.Lock)

    def reply(self, body: Mapping[str, Any]) -> tuple[dict[str, Any], float]:
        messages = [m for m in body.get("messages", []) if isinstance(m, dict)]
        first_user = next(
            (str(m.get("content", "")) for m in messages if m.get("role") == "user"), ""
        )
        results = sum(1 for m in messages if m.get("role") == "tool")
        if "WORKER_TASK" in first_user:
            if results == 0:
                return _tool_call("gj_bg_sleep", "shell", {"command": self.worker_command}), 0.0
            return _final("WORKER_DONE"), 0.0
        if results == 0:
            args = {"agent": "worker", "prompt": WORKER_PROMPT, "background": True}
            return _tool_call("gj_bg_delegate", "delegate", args), 0.0
        return _final("PARENT_DONE"), self.parent_hold

    def start(self) -> tuple[HTTPServer, threading.Thread]:  # ThreadingHTTPServer is one
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(60)

            def log_message(self, _format: str, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                self._send(b'{"data":[]}')

            def do_POST(self) -> None:
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict):
                        raise ValueError
                    with owner.lock:
                        owner.requests += 1
                    message, hold = owner.reply(body)
                    if hold:
                        time.sleep(hold)
                    payload = json.dumps(message).encode()
                    self._send(payload)
                except (ValueError, TypeError, OSError):
                    owner.bad_request = True
                    self.close_connection = True

            def _send(self, payload: bytes) -> None:
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    self.close_connection = True

        # Threaded: the parent's held reply must not block the worker's request.
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        return server, thread


def _tool_call(call_id: str, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": "synthetic",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            },
        }],
    }


def _final(text: str) -> dict[str, Any]:
    return {
        "id": "synthetic",
        "choices": [{
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": text},
        }],
    }


def render_config(root: Path, port: int) -> str:
    quote = json.dumps
    tools = ["delegate", "shell"]
    return f"""schema_version = 3
[providers.models.custom.fixture]
uri = {quote(f"http://127.0.0.1:{port}/v1")}
model = "golden"
wire_api = "chat_completions"
native_tools = true
timeout_secs = 120
[agents.golden]
model_provider = "custom.fixture"
risk_profile = "golden"
runtime_profile = "golden"
delegates = [{{ agent = "worker", mode = "independent" }}]
[agents.golden.workspace]
path = {quote(str(root / "workspace"))}
[agents.golden.memory]
backend = "none"
[agents.worker]
model_provider = "custom.fixture"
risk_profile = "golden"
runtime_profile = "golden"
[agents.worker.workspace]
path = {quote(str(root / "workspace"))}
[agents.worker.memory]
backend = "none"
[runtime_profiles.golden]
agentic = true
max_tool_iterations = 6
parallel_tools = false
[risk_profiles.golden]
level = "full"
workspace_only = true
allowed_tools = {quote(tools)}
auto_approve = {quote(tools)}
allowed_commands = ["sleep", "sh"]
[risk_profiles.golden.delegation_policy]
mode = "allow"
[reliability]
provider_retries = 0
"""


def _wait_for_marker(deadline: float) -> tuple[bool, bool]:
    """(seen alive, enumeration failed)."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        found = marker_pids()
        if found is None:
            return False, True
        if found:
            return True, False
        time.sleep(POLL_INTERVAL)
    return False, False


def run_variant(binary: Path, variant: str, deadline: float) -> dict[str, Any]:
    # The shell policy refuses `&` and redirects in a command line, so the
    # backgrounding lives in a script in the workspace that the worker runs.
    command = "sh bg.sh" if variant in BACKGROUNDED else f"sleep {MARKER_SECONDS}"
    provider = TwoAgentProvider(
        parent_hold=PARENT_HOLD_SECONDS[variant], worker_command=command
    )
    server, thread = provider.start()
    try:
        with fixture_directory(prefix="local-agent-gj-") as directory:
            root = Path(directory)
            for name in ("home", "workspace", "config"):
                (root / name).mkdir()
            (root / "config/config.toml").write_text(render_config(root, server.server_port))
            (root / "workspace/bg.sh").write_text(
                f"#!/bin/sh\nsleep {MARKER_SECONDS} </dev/null >/dev/null 2>&1 &\n"
            )
            env = base.build_environment(root / "home")
            argv = [
                str(binary), "--config-dir", str(root / "config"), "agent",
                "--agent", "golden", "--message", PARENT_PROMPT,
            ]
            process = _spawn(argv, env, root, root / "run.log")
            seen, failed = _wait_for_marker(min(deadline, SEE_DEADLINE))
            if seen and variant != "normal_exit":
                # Signal only once the task record exists, so the record check is
                # about cleanup and not about a record that was never written.
                end = time.monotonic() + 10
                while not read_task_rows(root) and time.monotonic() < end:
                    time.sleep(POLL_INTERVAL)
            try:
                if variant.endswith("sigterm") and seen:
                    os.kill(process.pid, signal.SIGTERM)
                elif variant.endswith("sigkill") and seen:
                    os.kill(process.pid, signal.SIGKILL)
                end = time.monotonic() + deadline
                while process.poll() is None and time.monotonic() < end:
                    time.sleep(POLL_INTERVAL)
            finally:
                owner_pid = process.pid
                _sigkill_group(process)  # only the leader's group; the marker is hunted below
            survivors: list[int] | None = []
            end = time.monotonic() + GRACE_SECONDS
            while time.monotonic() < end:
                survivors = marker_pids()
                if survivors is None or not survivors:
                    break
                time.sleep(POLL_INTERVAL)
            # The watchdog kills the groups first and settles the rows after, so
            # the rows are polled until they settle or the grace period ends.
            rows = read_task_rows(root)
            end = time.monotonic() + GRACE_SECONDS
            while (
                rows
                and any(st == "running" and pid_alive(pid) is False for st, pid in rows)
                and time.monotonic() < end
            ):
                time.sleep(POLL_INTERVAL)
                rows = read_task_rows(root)
            verdict = background_orphans_verdict(
                variant=variant,
                seen_alive=seen,
                survivors=survivors,
                rows=rows,
                owner_pid=owner_pid,
                enumeration_failed=failed,
                bad_request=provider.bad_request,
            )
            for pid in marker_pids() or []:  # never leave the unique sleep behind
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            return {"variant": variant, "verdict": verdict, "pass": bool(verdict["pass"]),
                    "rows": rows, "run_log_tail": _log_tail(root / "run.log")}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_background_no_orphans(binary: Path, fixture: Path, deadline: float) -> dict[str, Any]:
    case = "background_no_orphans"
    if os.name != "posix":
        return {"case": case, "status": "unsupported_platform", "case_pass": False}
    if marker_pids():
        return {"case": case, "status": "setup_failed",
                "detail": "a sleep with the marker duration is already running",
                "case_pass": False}
    runs = [run_variant(binary, variant, deadline) for variant in VARIANTS]
    return {
        "case": case,
        "status": "completed",
        "case_pass": all(run["pass"] for run in runs),
        "variants": {run["variant"]: run["verdict"] for run in runs},
        "run_log_tails": {run["variant"]: run["run_log_tail"] for run in runs if not run["pass"]},
        "task_rows": {run["variant"]: run["rows"] for run in runs},
    }
