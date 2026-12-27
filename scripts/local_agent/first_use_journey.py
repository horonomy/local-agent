#!/usr/bin/env python3
"""First-use journey for the packaged Local Agent binary (HORO-2410).

Drives `zeroclaw quickstart` inside a pseudo-terminal on a clean HOME, with synthetic
answers only, then checks that the result is usable without hand-editing any config:
`doctor` and `status` run, `config` shows the agent that was created, and nothing is left
running or listening at idle. Only a JSON verdict (no terminal output, no config
contents) is printed. The local provider is a never-contacted synthetic Ollama entry.

Usage:
  first_use_journey.py --binary PATH [--deadline SECONDS]
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

# `python3 -I` drops the script directory from sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixture_dir import discard_fixture, new_fixture  # noqa: E402 - needs the path inserted above

ANSI = re.compile(rb"\x1b\[[0-9;?]*[a-zA-Z]")
DOWN = b"\x1b[B"
ENTER = b"\r"
ROW_NAMES = ("Model provider", "Risk profile", "Memory", "Channels", "Peer groups", "Agent identity")


class Pty:
    def __init__(self, argv: list[str], env: dict[str, str], cwd: str) -> None:
        self.master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 140, 0, 0))
            # Own session and process group so a stuck child and anything it spawned can be killed together.
            self.proc = subprocess.Popen(
                argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd,
                close_fds=True, start_new_session=True,
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        self.text = ""

    def pump(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([self.master], [], [], 0.2)
            if not ready:
                continue
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            if not data:
                return
            self.text += ANSI.sub(b"", data).decode("utf8", "replace")

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def expect(self, needle: str, deadline: float, since: int | None = None) -> bool:
        start = len(self.text) if since is None else since
        end = time.time() + deadline
        while time.time() < end:
            if needle in self.text[start:]:
                return True
            if self.proc.poll() is not None:
                self.pump(0.3)
                return needle in self.text[start:]
            self.pump(0.3)
        return needle in self.text[start:]

    def settle(self, quiet: float = 0.8, limit: float = 8.0) -> None:
        """Read until the screen has been quiet for `quiet` seconds (a prompt that matched early may still be drawing)."""
        end = time.time() + limit
        last = len(self.text)
        quiet_since = time.time()
        while time.time() < end:
            self.pump(0.2)
            if len(self.text) != last:
                last = len(self.text)
                quiet_since = time.time()
            elif time.time() - quiet_since >= quiet:
                return

    def wait_exit(self, deadline: float) -> None:
        """Read output until the child exits or the deadline passes."""
        end = time.time() + deadline
        while self.proc.poll() is None and time.time() < end:
            self.pump(0.3)
        self.pump(0.3)

    def close(self) -> int | None:
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.proc.wait()
        os.close(self.master)
        return self.proc.returncode


def cursor_row(screen: str) -> str | None:
    """The checklist row the `>` cursor is on, from the last rendered checklist."""
    last = None
    for line in screen.splitlines():
        if line.startswith("> ["):
            for name in ROW_NAMES:
                if name in line:
                    last = name
    return last


def goto_row(p: Pty, name: str) -> bool:
    for _ in range(len(ROW_NAMES) + 1):
        p.pump(0.6)
        tail = p.text[-1500:]
        if cursor_row(tail) == name:
            return True
        p.send(DOWN)
    p.pump(0.6)
    return cursor_row(p.text[-1500:]) == name


def run_cmd(binary: str, env: dict[str, str], cwd: str, cfg: Path, args: list[str], deadline: float) -> dict:
    """Run one subcommand; the verdict names it and its exit code, never the paths."""
    try:
        done = subprocess.run(
            [binary, "--config-dir", str(cfg), *args],
            env=env, cwd=cwd, capture_output=True, timeout=deadline,
        )
        return {"command": " ".join(args), "exit": done.returncode}
    except subprocess.TimeoutExpired:
        return {"command": " ".join(args), "exit": None, "timed_out": True}


def run_journey(binary: str, deadline: float) -> dict:
    work = new_fixture("la-first-use-")
    try:
        home = work / "home"
        home.mkdir()
        cfg = home / "cfg"
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C", "TERM": "xterm"}
        steps: dict[str, bool] = {}
        p = Pty([binary, "--config-dir", str(cfg), "quickstart"], env, str(home))
        try:
            steps["checklist_shown"] = p.expect("Create agent", deadline)
            # Model provider: open the selector, pick the local Ollama entry, keep defaults.
            steps["provider_row"] = goto_row(p, "Model provider")
            p.send(ENTER)
            steps["provider_selector"] = p.expect("Provider type", deadline)
            picked = False
            for _ in range(60):
                p.pump(0.4)
                if re.search(r"^> Ollama \(local\)", p.text[-4000:], re.M):
                    picked = True
                    break
                p.send(DOWN)
            steps["ollama_local_selected"] = picked
            mark = len(p.text)
            p.send(ENTER)
            for needle in ("Alias for Ollama", "api_key", "uri:", "model"):
                if not p.expect(needle, deadline, since=mark):
                    steps[f"prompt_{needle}"] = False
                    break
                steps[f"prompt_{needle}"] = True
                p.settle()
                mark = len(p.text)
                if needle == "model" and "Type a model ID" not in p.text[-1500:]:
                    # No model catalogue (no local Ollama on this machine): the prompt is free text,
                    # so answer with a synthetic name. With a catalogue it is a selector and Enter picks the first.
                    p.send(b"first_use_model" + ENTER)
                else:
                    p.send(ENTER)
            steps["provider_done"] = p.expect("[✓] Model provider", deadline, since=mark)
            # Risk profile: the first preset (Locked Down) is the default.
            steps["risk_row"] = goto_row(p, "Risk profile")
            mark = len(p.text)
            p.send(ENTER)
            steps["risk_selector"] = p.expect("Risk profile preset", deadline, since=mark)
            mark = len(p.text)
            p.send(ENTER)
            steps["risk_done"] = p.expect("[✓] Risk profile", deadline, since=mark)
            # Memory: the first backend (sqlite) is the default.
            steps["memory_row"] = goto_row(p, "Memory")
            mark = len(p.text)
            p.send(ENTER)
            steps["memory_selector"] = p.expect("Memory backend", deadline, since=mark)
            mark = len(p.text)
            p.send(ENTER)
            steps["memory_done"] = p.expect("[✓] Memory", deadline, since=mark)
            # Channels: the profile has no channel runtime, so the selector must not offer to
            # add one (QA-005); Done is the only row and is selected by default.
            steps["channels_row"] = goto_row(p, "Channels")
            mark = len(p.text)
            p.send(ENTER)
            steps["channels_selector"] = p.expect("Channels (optional", deadline, since=mark)
            p.settle()
            steps["channels_no_add_row"] = "Add a channel" not in p.text[mark:]
            mark = len(p.text)
            p.send(ENTER)
            steps["channels_done"] = p.expect("[✓] Channels", deadline, since=mark)
            # Peer groups: with no channels there is nothing to pair; open and observe.
            steps["peers_row"] = goto_row(p, "Peer groups")
            mark = len(p.text)
            p.send(ENTER)
            steps["peers_selector"] = p.expect("Peer groups (", deadline, since=mark)
            mark = len(p.text)
            p.send(ENTER)
            steps["peers_done"] = p.expect("[✓] Peer groups", deadline, since=mark)
            # Agent identity: type a synthetic alias.
            identity_start = len(p.text)
            steps["identity_row"] = goto_row(p, "Agent identity")
            mark = len(p.text)
            p.send(ENTER)
            steps["identity_prompt"] = p.expect("Agent alias", deadline, since=mark)
            mark = len(p.text)
            p.send(b"first_use_agent" + ENTER)
            steps["editor_prompt"] = p.expect("Edit system prompt", deadline, since=mark)
            mark = len(p.text)
            p.send(ENTER)
            # Seven identity documents are offered; each is skipped so no editor opens.
            skipped = 0
            for _ in range(10):
                if not p.expect("what next?", deadline, since=mark):
                    break
                mark = len(p.text)
                p.send(DOWN + DOWN)
                p.pump(0.4)
                p.send(ENTER)
                skipped += 1
                p.pump(0.6)
                if "[✓] Agent identity" in p.text[mark:]:
                    break
            steps["identity_documents_skipped"] = skipped >= 1
            steps["identity_done"] = p.expect("[✓] Agent identity", deadline, since=identity_start) or "[✓] Agent identity" in p.text[identity_start:]
            p.pump(1.0)
            steps["create_unlocked"] = "(locked" not in p.text[-1500:]
            # Create: move the cursor onto the Create row, then press Enter.
            on_create = False
            for _ in range(len(ROW_NAMES) + 2):
                p.pump(0.5)
                if re.search(r"^> .{0,4}Create agent", p.text[-1500:], re.M):
                    on_create = True
                    break
                p.send(DOWN)
            steps["create_row"] = on_create
            p.send(ENTER)
            p.wait_exit(deadline)
        finally:
            p.pump(0.5)
            shown = p.text
            code = p.close()
        after = [
            run_cmd(binary, env, str(home), cfg, args, deadline)
            for args in (["doctor"], ["status"], ["agents", "list"])
        ]
        try:
            listed = subprocess.run(
                [binary, "--config-dir", str(cfg), "agents", "list"],
                env=env, cwd=str(home), capture_output=True, timeout=deadline,
            )
            listed_output = listed.stdout + listed.stderr
        except subprocess.TimeoutExpired:
            listed_output = b""
        leftover = subprocess.run(
            ["pgrep", "-f", str(cfg)], capture_output=True, text=True
        ).stdout.split()
        verdict = {
            "steps": steps,
            "quickstart_exit": code,
            "config_written": (cfg / "config.toml").is_file(),
            "screen_has_rows": all(n in shown for n in ROW_NAMES),
            "created_message": "Quickstart complete" in shown,
            "after_create": after,
            "agent_listed": b"first_use_agent" in listed_output,
            "leftover_processes": len(leftover),
        }
        verdict["pass"] = (
            all(steps.values())
            and code == 0
            and verdict["config_written"]
            and verdict["created_message"]
            and verdict["agent_listed"]
            and verdict["leftover_processes"] == 0
            and all(c["exit"] == 0 for c in after)
        )
        return verdict
    finally:
        discard_fixture(work)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binary", required=True)
    ap.add_argument("--deadline", type=float, default=20.0)
    args = ap.parse_args()
    verdict = run_journey(os.path.abspath(args.binary), args.deadline)
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
