#!/usr/bin/env python3
"""Fail when Local Agent docs point at the upstream project or at CLI commands that do not exist.

Checks (HORO-2436):
  1. Active user paths (README, docs home, docs/book/src/local-agent) carry no upstream
     reference except a plain attribution link to the upstream repository root.
  2. docs/book/book.toml names this repository, not upstream.
  3. A CNAME file, if one exists, does not name an upstream domain.
  4. Inherited docs (the rest of docs/book/src) never gain upstream references: each file
     is compared with the committed baseline, so the count can only go down.
  5. With --binary, every `zeroclaw <command>` in the active docs' code is a real, current
     command of that binary.

Usage:
  scripts/ci/check_stale_upstream.py [--binary PATH] [--write-baseline]
The baseline is scripts/ci/stale_upstream_baseline.json. Everything runs locally; nothing is
uploaded.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = [
    "README.md",
    "docs/book/src/introduction.md",
    "docs/book/src/local-agent",
    "docs/book/src/setup/local-agent-minimal.md",
]
INHERITED_ROOT = "docs/book/src"
BASELINE = "scripts/ci/stale_upstream_baseline.json"
UPSTREAM = re.compile(r"zeroclaw-labs|zeroclaw\.(?:com|dev|ai|org|net|io)\b", re.IGNORECASE)
ATTRIBUTION_URL = re.compile(r"https://github\.com/zeroclaw-labs/zeroclaw(?![\w/.-])")
# `zeroclaw <command>`, also as `./zeroclaw`, `target/release/zeroclaw` or with extra spaces.
# A command after global flags (`zeroclaw --config-dir x bogus`) is a known limit.
COMMAND = re.compile(r"(?<![\w.~-])(?:[\w.-]*/)*zeroclaw[ \t]+([A-Za-z][\w-]*)")
EXPECTED_REPO_URL = "https://github.com/horonomy/local-agent"
SKIP_PARTS = {"target", "node_modules", ".git"}
# Commands a page documents on purpose although the packaged binary lacks them. Each entry
# needs a reason; the page itself must say the command is absent from the default build.
UNSHIPPED_COMMANDS = {
    "docs/book/src/local-agent/wasm-plugins.md": {
        "plugin": "opt-in plugin host; the page states it is not in local-agent-minimal",
    },
}


def markdown_files(root: Path, entries: list[str]) -> list[Path]:
    found: list[Path] = []
    for entry in entries:
        path = root / entry
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found.extend(p for p in sorted(path.rglob("*.md")) if not SKIP_PARTS & set(p.parts))
    return found


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def upstream_hits(text: str) -> list[tuple[int, str]]:
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        if UPSTREAM.search(ATTRIBUTION_URL.sub("", line)):
            hits.append((number, line.strip()[:100]))
    return hits


def active_findings(root: Path) -> list[str]:
    findings = []
    for path in markdown_files(root, ACTIVE):
        for number, line in upstream_hits(path.read_text(encoding="utf-8")):
            findings.append(f"{rel(root, path)}:{number}: upstream reference outside attribution: {line}")
    return findings


def book_toml_findings(root: Path) -> list[str]:
    path = root / "docs/book/book.toml"
    if not path.is_file():
        return ["docs/book/book.toml: missing"]
    text = path.read_text(encoding="utf-8")
    findings = []
    for key in ("title", "site-url", "git-repository-url", "edit-url-template"):
        match = re.search(rf'(?m)^{re.escape(key)}\s*=\s*"([^"]*)"', text)
        if match and re.search(r"zeroclaw", match.group(1), re.IGNORECASE):
            findings.append(f"docs/book/book.toml: {key} names upstream: {match.group(1)}")
    repo = re.search(r'(?m)^git-repository-url\s*=\s*"([^"]*)"', text)
    if repo is None or repo.group(1).rstrip("/") != EXPECTED_REPO_URL:
        findings.append(f"docs/book/book.toml: git-repository-url must be {EXPECTED_REPO_URL}")
    return findings


def cname_findings(root: Path) -> list[str]:
    findings = []
    docs = root / "docs"
    if not docs.is_dir():
        return findings
    for path in sorted(docs.rglob("CNAME")):
        if SKIP_PARTS & set(path.parts):
            continue
        if "zeroclaw" in path.read_text(encoding="utf-8", errors="replace").lower():
            findings.append(f"{rel(root, path)}: CNAME names an upstream domain")
    return findings


def inherited_counts(root: Path) -> dict[str, int]:
    active = {p for p in markdown_files(root, ACTIVE)}
    counts = {}
    for path in markdown_files(root, [INHERITED_ROOT]):
        if path in active:
            continue
        count = len(upstream_hits(path.read_text(encoding="utf-8")))
        if count:
            counts[rel(root, path)] = count
    return counts


def ratchet_findings(counts: dict[str, int], baseline: dict[str, int]) -> list[str]:
    findings = []
    for path, count in sorted(counts.items()):
        allowed = baseline.get(path, 0)
        if count > allowed:
            findings.append(f"{path}: {count} upstream references, baseline allows {allowed}")
    return findings


def parse_commands(help_text: str) -> dict[str, str]:
    commands: dict[str, str] = {}
    in_block = False
    for line in help_text.splitlines():
        if line.strip() == "Commands:":
            in_block = True
            continue
        if in_block:
            match = re.match(r"^\s{2}([a-z][a-z0-9-]*)\s+(.*)$", line)
            if match:
                commands[match.group(1)] = match.group(2).strip()
            elif line.strip() == "" or not line.startswith(" "):
                break
    return commands


def cli_commands(binary: str) -> dict[str, str]:
    try:
        result = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"could not run `{binary} --help`: {error}") from error
    commands = parse_commands(result.stdout)
    if not commands:
        raise SystemExit(f"could not read the command list from `{binary} --help`")
    return commands


def code_segments(text: str) -> list[tuple[int, str]]:
    segments = []
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            segments.append((number, line))
        else:
            segments.extend((number, span) for span in re.findall(r"`([^`]+)`", line))
    return segments


def command_findings(root: Path, commands: dict[str, str]) -> list[str]:
    findings = []
    for path in markdown_files(root, ACTIVE):
        allowed = UNSHIPPED_COMMANDS.get(rel(root, path), {})
        for number, segment in code_segments(path.read_text(encoding="utf-8")):
            for name in COMMAND.findall(segment):
                if name in allowed:
                    continue
                if name not in commands:
                    findings.append(f"{rel(root, path)}:{number}: `zeroclaw {name}` is not a command of this binary")
                elif commands[name].lower().startswith("deprecated"):
                    findings.append(f"{rel(root, path)}:{number}: `zeroclaw {name}` is deprecated: {commands[name][:60]}")
    return findings


def load_baseline(root: Path) -> dict[str, int]:
    path = root / BASELINE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def run(root: Path, binary: str | None) -> list[str]:
    findings = active_findings(root) + book_toml_findings(root) + cname_findings(root)
    findings += ratchet_findings(inherited_counts(root), load_baseline(root))
    if binary:
        findings += command_findings(root, cli_commands(binary))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--binary", help="packaged zeroclaw binary; enables the command check")
    parser.add_argument("--write-baseline", action="store_true", help="record the current inherited counts")
    args = parser.parse_args()
    if args.write_baseline:
        counts = inherited_counts(args.root)
        (args.root / BASELINE).write_text(json.dumps(counts, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"baseline written: {len(counts)} files, {sum(counts.values())} references")
        return 0
    findings = run(args.root, args.binary)
    for finding in findings:
        print(finding, file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
