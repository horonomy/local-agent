#!/usr/bin/env python3
"""Packaged-binary desktop smoke for MVP 4.0 (HORO-2403).

Drives an already-built `zeroclaw` binary (the packaged one, not a cargo test)
through the interactive `agent` command inside a pty. A scripted loopback
OpenAI-compatible provider asks for `computer_use` and `capture`; the harness
plays the operator and answers the CLI approval prompt, which is the only way
a forced-Ask tool runs. The target is the harmless `LaGuiFixture` app.

Two legs:

* approved: the fixture is on `window_allowlist`. The field is clicked, text is
  typed, the button is clicked and a local screenshot is taken. Pass means the
  fixture state shows the click and the typed text, a local PNG exists, and the
  typed text never reaches the provider in a tool result.
* unlisted: `window_allowlist` is empty. Pass means the fixture received no
  event.

Screenshots and logs stay in a private temporary directory that is deleted on
exit; only a JSON verdict (no pixels, no typed text) is printed. Screenshots
are never sent to the provider (`attach_images_to_provider = false`).

macOS may refuse the first run until the launching terminal holds Accessibility
and Screen Recording permission. That is reported as `permission_missing`, not
as a pass, and nothing here requests or grants it.
"""

from __future__ import annotations

import argparse
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from golden_journey import response_bytes  # noqa: E402

TYPED = "hello-gui"
FINAL = "SMOKE_DONE"
FIXTURE_SRC = Path(__file__).resolve().parent / "desktop_fixture" / "main.swift"
APPROVAL = re.compile(r"\[Y\]")
PERMISSION = re.compile(r"permission", re.IGNORECASE)
REAP_SECONDS = 5.0
_T0 = time.monotonic()
# Everything a hard exit must still clean up: spawned processes and private dirs.
_PIDS: set[int] = set()
_DIRS: list[Path] = []


def log(step: str) -> None:
    """Per-step progress on stderr; never carries typed text or pixels."""
    print(f"[smoke +{time.monotonic() - _T0:7.1f}s] {step}", file=sys.stderr, flush=True)


def cleanup_all() -> None:
    """Best-effort teardown used by the watchdog before a hard exit."""
    for pid in list(_PIDS):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for d in list(_DIRS):
        shutil.rmtree(d, ignore_errors=True)


def install_watchdog(seconds: int, version: str) -> None:
    def expired(_sig: int, _frm: Any) -> None:
        log("global watchdog expired; killing spawned processes and removing private dirs")
        cleanup_all()
        print(json.dumps({"version": version, "status": "watchdog_timeout", "pass": False}), flush=True)
        os._exit(3)

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)


def leg_passes(
    name: str,
    *,
    final_state: str,
    initial_state: str,
    provider_requests: int,
    approvals: int,
    local_png: bool,
    leaked: bool,
    timed_out: bool,
    permission_missing: bool,
) -> bool:
    """A leg passes only if the agent really tried the tool and the outcome matches."""
    if timed_out or permission_missing or leaked or provider_requests < 2 or approvals < 1:
        return False
    if name == "approved":
        return final_state == f"clicks=1 text={TYPED}" and local_png
    return final_state == initial_state


def reap(pid: int) -> str:
    """Collect the child without ever blocking: close-out must not hang the run."""
    end = time.monotonic() + REAP_SECONDS
    while time.monotonic() < end:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return "already_reaped"
        if done:
            return "reaped"
        time.sleep(0.1)
    return "unreapable"


def build_fixture(work: Path) -> Path:
    app = work / "LaGuiFixture.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    subprocess.run(
        [
            "swiftc",
            "-O",
            "-target",
            f"{os.uname().machine}-apple-macos13.0",
            "-o",
            str(app / "Contents/MacOS/LaGuiFixture"),
            str(FIXTURE_SRC),
        ],
        check=True,
    )
    (app / "Contents/Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<plist version="1.0"><dict>'
        "<key>CFBundleExecutable</key><string>LaGuiFixture</string>"
        "<key>CFBundleIdentifier</key><string>local.horonomy.la-gui-fixture</string>"
        "<key>CFBundleName</key><string>LaGuiFixture</string>"
        "<key>CFBundlePackageType</key><string>APPL</string>"
        "</dict></plist>\n"
    )
    subprocess.run(
        ["codesign", "--force", "--sign", "-", str(app)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return app


def read_state(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def launch_fixture(app: Path, state: Path) -> tuple[int, tuple[int, int, int, int]]:
    state.unlink(missing_ok=True)
    subprocess.run(["open", "-n", "-a", str(app), "--args", str(state)], check=True)
    end = time.monotonic() + 20
    while not read_state(state).startswith("ready"):
        if time.monotonic() > end:
            raise RuntimeError("fixture never became ready")
        time.sleep(0.1)
    text = read_state(state)
    pid = int(re.search(r"pid=(\d+)", text).group(1))
    _PIDS.add(pid)
    frame = tuple(int(n) for n in text.split("frame=")[1].strip().split(","))
    time.sleep(1.5)  # let the bundle become the active application
    return pid, frame  # type: ignore[return-value]


def tool_call(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def plan(app_name: str, frame: tuple[int, int, int, int]) -> list[tuple[str, dict]]:
    wx, wy, ww, wh = frame
    title_bar = wh - 140
    return [
        ("computer_use", {"action": "click", "app": app_name, "x": wx + 180, "y": wy + title_bar + 48}),
        ("computer_use", {"action": "type", "app": app_name, "text": TYPED}),
        ("computer_use", {"action": "click", "app": app_name, "x": wx + 80, "y": wy + title_bar + 104}),
        ("capture", {"action": "screenshot", "region": f"{wx},{wy},{ww},{wh}"}),
    ]


class Provider:
    def __init__(self, steps: list[tuple[str, dict]]) -> None:
        self.steps = steps
        self.tool_results: list[str] = []
        self.requests = 0
        self.lock = threading.Lock()

    def reply(self, body: dict[str, Any]) -> dict[str, Any]:
        results = [
            str(m.get("content", ""))
            for m in body.get("messages", [])
            if isinstance(m, dict) and m.get("role") == "tool"
        ]
        with self.lock:
            self.requests += 1
            self.tool_results = results
        index = len(results)
        if index < len(self.steps):
            name, args = self.steps[index]
            message = tool_call(f"smoke_{index}", name, args)
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": FINAL}
            finish = "stop"
        return {
            "id": "synthetic",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        }


def serve(provider: Provider) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("content-length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            payload, ctype = response_bytes(provider.reply(body), bool(body.get("stream")))
            self.send_response(200)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server


def render_config(root: Path, port: int, allowlist: list[str]) -> str:
    q = json.dumps
    tools = ["computer_use", "capture"]
    return f"""schema_version = 3
[providers.models.custom.fixture]
uri = {q(f"http://127.0.0.1:{port}/v1")}
model = "smoke"
wire_api = "chat_completions"
native_tools = true
timeout_secs = 30
[agents.smoke]
model_provider = "custom.fixture"
risk_profile = "smoke"
runtime_profile = "smoke"
[agents.smoke.workspace]
path = {q(str(root / "workspace"))}
[agents.smoke.memory]
backend = "none"
[runtime_profiles.smoke]
agentic = true
max_tool_iterations = 8
parallel_tools = false
[risk_profiles.smoke]
level = "supervised"
workspace_only = true
allowed_tools = {q(tools)}
[computer_use]
enabled = true
window_allowlist = {q(allowlist)}
[capture]
enabled = true
attach_images_to_provider = false
[reliability]
provider_retries = 0
"""


def drive(binary: Path, root: Path, deadline: float) -> dict[str, Any]:
    """Run the agent in a pty, answering every approval prompt with yes."""
    pid, fd = pty.fork()
    if pid == 0:
        # Never return into the harness from the forked copy: only exec or die.
        try:
            os.chdir(root)
            env = {
                "HOME": str(root / "home"),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "LANG": "C",
                "NO_COLOR": "1",
                "TERM": "dumb",
            }
            os.execve(
                str(binary),
                [str(binary), "--config-dir", str(root / "config"), "agent", "--agent", "smoke"],
                env,
            )
        finally:
            os._exit(127)
    _PIDS.add(pid)
    log("agent spawned in pty")
    out = b""
    sent = False
    approvals = 0
    seen_prompts = 0
    end = time.monotonic() + deadline
    last_output = time.monotonic()
    status = None
    while time.monotonic() < end:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            if not out:
                log("agent first output")
            out += chunk
            last_output = time.monotonic()
        text = out.decode("utf-8", "replace")
        if not sent and time.monotonic() - last_output > 2.0:
            os.write(fd, b"Run the desktop smoke.\n")
            sent = True
            log("prompt sent")
        prompts = len(APPROVAL.findall(text))
        while seen_prompts < prompts:
            seen_prompts += 1
            approvals += 1
            os.write(fd, b"y\n")
            log(f"approval {approvals} answered")
        if FINAL in text.split("Run the desktop smoke.")[-1] and sent:
            log("final marker seen")
            time.sleep(1.0)
            break
        done, st = os.waitpid(pid, os.WNOHANG)
        if done:
            status = st
            break
    timed_out = status is None and time.monotonic() >= end
    if timed_out:
        log(f"deadline {deadline:.0f}s reached; sent={sent} approvals={approvals} output_bytes={len(out)}")
    for sig in (signal.SIGTERM, signal.SIGKILL) if status is None else ():
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            break
        time.sleep(0.5)
    try:
        os.close(fd)  # a child blocked draining the pty cannot exit while the master stays open
    except OSError:
        pass
    log(f"child {reap(pid) if status is None else 'exited'}")
    _PIDS.discard(pid)
    return {"output": out.decode("utf-8", "replace"), "approvals": approvals, "timed_out": timed_out}


def has_local_png(root: Path) -> bool:
    for path in root.rglob("*.png"):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 1000:
            return True
    return False


def run_leg(name: str, binary: Path, app: Path, deadline: float) -> dict[str, Any]:
    app_name = app.stem
    with tempfile.TemporaryDirectory(prefix="local-agent-ds-") as d:
        root = Path(d)
        _DIRS.append(root)
        for sub in ("home", "workspace", "config"):
            (root / sub).mkdir()
        state = root / "state.txt"
        log(f"leg {name}: launching fixture")
        fixture_pid, frame = launch_fixture(app, state)
        initial_state = read_state(state).strip()
        log(f"leg {name}: fixture ready")
        provider = Provider(plan(app_name, frame))
        server = serve(provider)
        result: dict[str, Any] = {"leg": name}
        try:
            allow = [app_name] if name == "approved" else []
            (root / "config/config.toml").write_text(render_config(root, server.server_port, allow))
            run = drive(binary, root, deadline)
            log(f"leg {name}: agent finished timed_out={run['timed_out']}")
            final_state = read_state(state).strip()
            text = run["output"]
            png = has_local_png(root)
            leaked = any(TYPED in r for r in provider.tool_results)
            result.update(
                approvals_answered=run["approvals"],
                timed_out=run["timed_out"],
                provider_requests=provider.requests,
                fixture_state=final_state.replace(TYPED, "<typed>"),
                local_png=png,
                typed_text_in_provider_results=leaked,
                permission_missing=bool(PERMISSION.search("\n".join(provider.tool_results) + text)),
            )
            result["pass"] = leg_passes(
                name,
                final_state=final_state,
                initial_state=initial_state,
                provider_requests=provider.requests,
                approvals=run["approvals"],
                local_png=png,
                leaked=leaked,
                timed_out=run["timed_out"],
                permission_missing=result["permission_missing"],
            )
            log(f"leg {name}: pass={result['pass']}")
        finally:
            server.shutdown()
            server.server_close()
            subprocess.run(["kill", str(fixture_pid)], check=False)
            _PIDS.discard(fixture_pid)
            if root in _DIRS:
                _DIRS.remove(root)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--binary", required=True, type=Path, help="packaged zeroclaw binary")
    parser.add_argument("--deadline", type=float, default=90.0, help="seconds per leg")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print(json.dumps({"status": "unsupported_platform", "pass": False}))
        return 2
    binary = args.binary.resolve()
    if not os.access(binary, os.X_OK):
        print(json.dumps({"status": "binary_not_executable", "pass": False}))
        return 2
    version = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, timeout=30
    ).stdout.strip()
    log(f"version {version}")

    install_watchdog(int(args.deadline * 2 + 180), version)
    work = Path(tempfile.mkdtemp(prefix="local-agent-ds-app-"))
    _DIRS.append(work)
    try:
        log("building fixture")
        app = build_fixture(work)
        legs = [run_leg(n, binary, app, args.deadline) for n in ("approved", "unlisted")]
    except Exception as exc:  # noqa: BLE001 - report the failure class, never raw output
        log(f"harness error: {type(exc).__name__}")
        cleanup_all()
        print(json.dumps({"version": version, "status": "harness_error", "error": type(exc).__name__, "pass": False}))
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    verdict = {"version": version, "legs": legs, "pass": all(l["pass"] for l in legs)}
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
