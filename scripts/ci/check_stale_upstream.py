#!/usr/bin/env python3
"""Fail when Local Agent docs point at the upstream project or at CLI commands that do not exist.

Checks (HORO-2436):
  1. Active user paths (README, docs home, docs/book/src/local-agent) carry no upstream
     reference except a plain attribution link to the upstream repository root.
  2. docs/book/book.toml names this repository, not upstream.
  3. A CNAME file, if one exists, does not name an upstream domain.
  4. Inherited docs (the rest of docs/book/src) never gain upstream references: each file
     is compared with the committed baseline, so the count can only go down.
  5. Minimal-profile user strings and outbound HTTP identity never name upstream (F1,
     HORO-2412); see IDENTITY_MESSAGES and IDENTITY_SOURCES.
  6. With --binary, every `zeroclaw <command>` in the active docs' code is a real, current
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
ACTIVE = ["README.md", "docs/book/src/introduction.md", "docs/book/src/local-agent"]
INHERITED_ROOT = "docs/book/src"
BASELINE = "scripts/ci/stale_upstream_baseline.json"
UPSTREAM_HOST = r"zeroclaw\.(?:com|dev|ai|org|net|io|co|xyz|cloud|me|us|uk|info|tech|site)\b"
UPSTREAM_IDENTIFIER = r"zeroclaw-labs|" + UPSTREAM_HOST
UPSTREAM = re.compile(UPSTREAM_IDENTIFIER, re.IGNORECASE)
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

# Fluent messages shown by the local-agent-minimal binary. Product name or upstream
# ownership in them is a regression; `zeroclaw <command>` examples stay lowercase and pass.
IDENTITY_LOCALES = ("en", "es", "fr", "ja", "zh-CN")
IDENTITY_MESSAGES = {
    "crates/zeroclaw-runtime/locales/{locale}/cli.ftl": (
        "cli-about",
        "cli-config-about",
        "cli-status-title",
        "cli-security-status-title",
        "cli-skills-install-tier-community",
        "cli-skills-install-tier-configured-registry",
        "cli-skills-install-registry-not-configured",
        "cli-no-dashboard-in-build",
        "cli-update-cli-only-needs-standard",
        "cli-update-about",
        "cli-update-long-about",
        "cli-desktop-long-about",
        "cli-desktop-about",
        "cli-desktop-download",
        "cli-desktop-linux-pkg",
        "cli-desktop-download-at",
        "cli-desktop-launching",
        "cli-desktop-not-installed",
        "cli-standalone-daemon-owned",
        "cli-config-data-dir-root-owner",
        "cli-config-lifecycle-dir-root-owner",
    ),
    "crates/zeroclaw-runtime/locales/{locale}/tools.ftl": ("tool-proxy-config",),
}
IDENTITY_MESSAGE_BANNED = re.compile(r"ZeroClaw|\bZEROCLAW\b|(?i:" + UPSTREAM_IDENTIFIER + ")")
# Local Agent releases publish only local-agent-minimal-*.tar.gz archives, so the desktop
# messages must not promise a companion-app installer or package they do not have.
DESKTOP_MESSAGE_KEYS = frozenset(
    {
        "cli-desktop-about",
        "cli-desktop-long-about",
        "cli-desktop-download",
        "cli-desktop-linux-pkg",
        "cli-desktop-not-installed",
        "cli-desktop-download-at",
    }
)
UNPUBLISHED_ARTIFACT_BANNED = re.compile(r"\.deb\b|\.AppImage\b|\.dmg\b|Homebrew|brew install|download page", re.IGNORECASE)
# Source files whose string literals reach users or third-party servers in the minimal
# build. Provenance (NOTICE, UPSTREAM.md, README attribution, LICENSE) and internal
# identifiers (binary/crate names, ZEROCLAW_* variables) are deliberately not scanned.
_UP = r"(?i:" + UPSTREAM_IDENTIFIER + ")"
_BRAND = r'"[^"]*(?:\bZeroClaw\b|\bZEROCLAW\b)'
IDENTITY_SOURCES = {
    "crates/zeroclaw-api/src/product_identity.rs": re.compile(r"(?i)zeroclaw"),
    "crates/zeroclaw-providers/src/openrouter.rs": re.compile(_UP + r"|" + _BRAND),
    "crates/zeroclaw-tools/src/web_fetch.rs": re.compile(_UP + r"|" + _BRAND),
    "crates/zeroclaw-tools/src/web_search_tool.rs": re.compile(_UP + r"|" + _BRAND),
    "crates/zeroclaw-tools/src/weather_tool.rs": re.compile(_UP + r"|zeroclaw-weather|" + _BRAND),
    "crates/zeroclaw-hardware/src/datasheet.rs": re.compile(_UP + r"|" + _BRAND),
    "crates/zeroclaw-runtime/src/agent/loop_.rs": re.compile(_BRAND + "|(?i:" + UPSTREAM_HOST + ")"),
    "crates/zeroclaw-runtime/src/agent/agent.rs": re.compile(_BRAND + "|(?i:" + UPSTREAM_HOST + ")"),
    "crates/zeroclaw-runtime/src/doctor/mod.rs": re.compile(r"ZeroClaw Doctor|" + _BRAND + "|(?i:" + UPSTREAM_HOST + ")"),
    "src/main.rs": re.compile(
        r"ZeroClaw Status|Welcome to ZeroClaw|theonlyhennygod|fastest, smallest|curl -fsSL|zeroclaw-labs/zeroclaw/releases"
        r"|zeroclaw-labs/zeroclaw[^\s\"]*install\.sh|curl [^\n\"]*install\.sh"
        r"|provides \.deb|brew install --cask|companion app download page|Download it at"
    ),
    # Rust fallback literals for `zeroclaw update`; the upstream releases API constant used to
    # look up versions is a separate, deliberate dependency and is not matched here.
    "src/commands/update.rs": re.compile(
        r"ZeroClaw Status|theonlyhennygod|fastest, smallest|curl -fsSL"
        r"|zeroclaw-labs/zeroclaw[^\s\"]*install\.sh|curl [^\n\"]*install\.sh"
        r"|\"[^\"]*\bZeroClaw\b|\.deb\b|AppImage"
    ),
}

# `main.rs` and `update.rs` carry their own message patterns and legitimately name the upstream
# org (the releases API constant, test fixtures), so only the upstream host is matched there, in
# any case and any top-level domain, from the same definition.
for _name in ("src/main.rs", "src/commands/update.rs"):
    IDENTITY_SOURCES[_name] = re.compile(IDENTITY_SOURCES[_name].pattern + "|(?i:" + UPSTREAM_HOST + ")")


# A constant's value can sit on a later line than its name, so these sources are matched per
# `pub const ... ;` statement instead of per line.
STATEMENT_SOURCES = frozenset({"crates/zeroclaw-api/src/product_identity.rs"})
CONST_START = re.compile(r"pub(?:\([^)]*\))?\s+const\b")


def const_statements(text: str):
    """Yield (offset, statement) for each `pub const ... ;`, ignoring `;` inside string literals."""
    for start in CONST_START.finditer(text):
        in_string = False
        index = start.start()
        while index < len(text):
            char = text[index]
            if in_string:
                if char == "\\":
                    index += 1
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == ";":
                yield start.start(), text[start.start() : index + 1]
                break
            index += 1
        else:
            yield start.start(), text[start.start() :]


def rust_code_lines(text: str):
    """Source lines with comments dropped (`None`) and everything from a `#[cfg(test)] mod` on skipped.

    Doc and line comments and unit-test code are not user-visible output. Backslash line
    continuations are joined onto their first line so a wrapped string literal is matched whole;
    the following physical line yields `None` to keep line numbers aligned.
    """
    lines = text.splitlines()
    pending = ""
    for index, line in enumerate(lines):
        # Only a whole test module ends the scan; a single `#[cfg(test)]` item does not.
        if line.lstrip().startswith("#[cfg(test)]") and any(
            following.lstrip().startswith(("mod ", "pub mod "))
            for following in lines[index + 1 : index + 3]
        ):
            return
        stripped = line.lstrip()
        if stripped.startswith("//"):
            yield None
            continue
        if pending or line.endswith("\\"):
            joined = pending + (stripped if pending else line)
            if line.endswith("\\"):
                pending = joined[:-1]
                yield None
                continue
            pending = ""
            yield joined
            continue
        yield line


def ftl_messages(text: str) -> dict[str, str]:
    messages: dict[str, str] = {}
    key = None
    for line in text.splitlines():
        match = re.match(r"^([a-z][\w-]*)\s*=(.*)$", line)
        if match:
            key = match.group(1)
            messages[key] = match.group(2)
        elif key and (line.startswith(" ") or not line.strip()):
            messages[key] += "\n" + line
        else:
            key = None
    return messages


def identity_findings(root: Path) -> list[str]:
    findings = []
    in_repo = (root / "Cargo.toml").is_file()

    def missing(name: str) -> None:
        if in_repo:
            findings.append(f"{name}: identity-guarded file is missing")

    for template, keys in IDENTITY_MESSAGES.items():
        for locale in IDENTITY_LOCALES:
            name = template.format(locale=locale)
            path = root / name
            if not path.is_file():
                missing(name)
                continue
            messages = ftl_messages(path.read_text(encoding="utf-8"))
            for key in keys:
                if key not in messages:
                    # Other locales fall back to English for untranslated messages.
                    if in_repo and locale == "en":
                        findings.append(f"{name}: guarded message {key} is missing")
                elif IDENTITY_MESSAGE_BANNED.search(messages[key]):
                    findings.append(f"{name}: {key} names the upstream product")
                elif key in DESKTOP_MESSAGE_KEYS and UNPUBLISHED_ARTIFACT_BANNED.search(messages[key]):
                    findings.append(f"{name}: {key} advertises an artifact Local Agent releases do not publish")
    for name, banned in IDENTITY_SOURCES.items():
        path = root / name
        if not path.is_file():
            missing(name)
            continue
        text = path.read_text(encoding="utf-8")
        if name in STATEMENT_SOURCES:
            for offset, statement in const_statements(text):
                if banned.search(statement):
                    number = text.count("\n", 0, offset) + 1
                    snippet = " ".join(statement.split())[:100]
                    findings.append(f"{name}:{number}: upstream identity in user-visible string: {snippet}")
            continue
        for number, line in enumerate(rust_code_lines(text), 1):
            if line is not None and banned.search(line):
                findings.append(f"{name}:{number}: upstream identity in user-visible string: {line.strip()[:100]}")
    return findings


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
    if result.returncode != 0:
        raise SystemExit(f"`{binary} --help` exited with status {result.returncode}")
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
    findings += identity_findings(root)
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
