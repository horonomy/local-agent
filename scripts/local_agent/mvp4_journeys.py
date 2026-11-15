#!/usr/bin/env python3
"""MVP 4.0 consented browser and desktop journey catalogue (HORO-2403).

Every journey is classified exactly once:

* RUNNABLE_HERMETIC: needs only fakes, loopback fixtures and in-repo code. The
  executable evidence is the cited Rust test; this module only checks that the
  citation still resolves and prints the command that runs it.
* DEFINED_NOT_RUN: needs a real display, macOS consent, a real agent-browser
  install or a founder decision. Steps and expected results are written down
  but nothing here, and nothing in this repository, reports them as passing.

The module executes no journey, builds nothing and writes no files. The only
thing it can establish is catalogue consistency.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

RUNNABLE_HERMETIC = "RUNNABLE-HERMETIC"
DEFINED_NOT_RUN = "DEFINED-NOT-RUN"
CLASSIFICATIONS = (RUNNABLE_HERMETIC, DEFINED_NOT_RUN)


@dataclass(frozen=True)
class RustTest:
    path: str
    name: str


@dataclass(frozen=True)
class Journey:
    id: str
    title: str
    classification: str
    steps: tuple[str, ...]
    expected: tuple[str, ...]
    rust_tests: tuple[RustTest, ...] = ()
    owner_action: str = ""
    ci_gap: str = ""


def _t(path: str, *names: str) -> tuple[RustTest, ...]:
    return tuple(RustTest(path, name) for name in names)


BROWSER = "crates/zeroclaw-tools/src/browser.rs"
COMPUTER = "crates/zeroclaw-tools/src/computer_use.rs"
POLICY = "crates/zeroclaw-runtime/src/security/policy_engine.rs"
CONFIG = "crates/zeroclaw-config/src/scattered_types.rs"
CAPTURE = "crates/zeroclaw-tools/src/capture/tests.rs"
LAZY = "crates/zeroclaw-tools/src/mcp_lazy_tests.rs"
GRAPH = "tests/component/minimal_profile_feature_graph.rs"

JOURNEYS: tuple[Journey, ...] = (
    Journey(
        "MVP4-H1",
        "browser denied when no allowlist",
        RUNNABLE_HERMETIC,
        (
            "Build the standard BrowserTool with an empty allowed_domains list and ask it to open a URL.",
            "Under the strict local profile, repeat with an empty list and with a wildcard.",
            "Under the strict local profile, configure a non-loopback endpoint and a loopback endpoint without a pinned port.",
        ),
        (
            "Standard BrowserTool: the open is blocked (browser_tool_empty_allowlist_blocks, not the local profile).",
            "Strict local profile: empty or wildcard allowlist denies open; non-loopback and unpinned-port endpoints are refused.",
        ),
        _t(
            BROWSER,
            "browser_tool_empty_allowlist_blocks",
            "local_profile_empty_or_wildcard_allowlist_denies_open",
            "local_profile_requires_loopback_endpoints",
            "loopback_requires_a_pinned_port_in_every_host_form",
        ),
    ),
    Journey(
        "MVP4-H2",
        "browser stays in the allowed domain and resets on leaving it",
        RUNNABLE_HERMETIC,
        (
            "Allow one fixture host (the tests use fixture.example names with a fake agent-browser, not loopback) and open a page on it.",
            "Click a link whose target is a different, denied host.",
        ),
        (
            "The session is reset and the result names the host only.",
            "A failed reset poisons the session until a new allowed open succeeds.",
        ),
        _t(
            BROWSER,
            "click_leading_to_denied_domain_is_reset_and_returns_host_only",
            "failed_reset_poisons_session_until_allowed_open",
        ),
    ),
    Journey(
        "MVP4-H3",
        "computer_use denied with empty window_allowlist",
        RUNNABLE_HERMETIC,
        (
            "Enable computer_use with window_allowlist = [] and a fake backend.",
            "Request a click, a type and a key action.",
        ),
        (
            "Every action is denied and the backend is never called.",
            "The platform backend answers with an explicit error and performs no input.",
        ),
        _t(
            COMPUTER,
            "empty_allowlist_denies_every_action_without_touching_the_backend",
            "platform_backend_is_honest_and_never_acts",
        ),
        ci_gap=(
            "computer_use compiles only with feature local-desktop and no CI job builds it. "
            "Run locally: cargo test -p zeroclaw-tools --lib --features local-desktop "
            "empty_allowlist_denies_every_action_without_touching_the_backend "
            "platform_backend_is_honest_and_never_acts"
        ),
    ),
    Journey(
        "MVP4-H4",
        "computer_use and capture force Ask even under Full autonomy",
        RUNNABLE_HERMETIC,
        (
            "Evaluate the policy engine for computer_use and capture at Full autonomy with an empty always_ask list.",
            "Repeat with the tool unlisted and with a wildcard grant.",
        ),
        (
            "Listed tool: verdict is Ask.",
            "Unlisted or wildcard-only: denied, never granted implicitly.",
        ),
        _t(
            POLICY,
            "capture_always_asks_even_under_full_with_empty_always_ask",
            "engine_ask_forces_prompt_even_under_full",
        ),
    ),
    Journey(
        "MVP4-H5",
        "capture disabled by default",
        RUNNABLE_HERMETIC,
        ("Load a config with no [capture] section and the default CaptureConfig.",),
        ("enabled is false, attach_images_to_provider is false, config validates.",),
        _t(
            CONFIG,
            "default_is_disabled_closed_and_valid",
            "absent_section_in_root_config_is_default",
        ),
    ),
    Journey(
        "MVP4-H6",
        "a listed capture tool still needs Ask under Full",
        RUNNABLE_HERMETIC,
        (
            "Evaluate the policy engine for a profile that lists capture, at Full autonomy with an empty always_ask list.",
        ),
        (
            "Verdict is Ask. The cited test does not load [capture] config; it checks only the policy-engine forced Ask for a listed tool.",
        ),
        _t(POLICY, "capture_always_asks_even_under_full_with_empty_always_ask"),
    ),
    Journey(
        "MVP4-H7",
        "no Image attachment by default",
        RUNNABLE_HERMETIC,
        (
            "Run a screenshot through the capture tool with a fake backend and default limits.",
            "Repeat with attach_images_to_provider = true.",
        ),
        (
            "Default: result carries an id and size only, no path, no attachment.",
            "An attachment is declared only after the operator opted in.",
        ),
        _t(
            CAPTURE,
            "screenshot_reports_id_and_size_without_path_or_attachment",
            "attachment_is_declared_only_when_the_operator_opted_in",
        ),
    ),
    Journey(
        "MVP4-H8",
        "on-demand MCP spawns nothing until first call and reaps on idle",
        RUNNABLE_HERMETIC,
        (
            "Assemble a registry with an on-demand server backed by the stdio fixture.",
            "Check for children, make one call, wait past the idle window, call again.",
        ),
        (
            "No child exists after assembly; first call spawns exactly one.",
            "Idle expiry reaps the whole process tree; the next call respawns.",
        ),
        _t(
            LAZY,
            "assembly_spawns_no_child_for_on_demand_servers",
            "first_call_spawns_exactly_one_child_and_reuses_it",
            "idle_expiry_reaps_the_whole_tree_and_next_call_respawns",
        ),
    ),
    Journey(
        "MVP4-H9",
        "local-agent-minimal stays exactly agent-core",
        RUNNABLE_HERMETIC,
        ("Read the root Cargo feature graph.",),
        (
            "local-agent-minimal == [agent-core] and is never a default member.",
            "local-browser and local-desktop stay out of minimal, default and installer rows.",
        ),
        _t(
            GRAPH,
            "minimal_profile_is_exactly_agent_core_and_never_a_default",
            "local_capabilities_stay_out_of_minimal_default_and_installer_rows",
        ),
    ),
    Journey(
        "MVP4-N1",
        "real agent-browser on a loopback page",
        DEFINED_NOT_RUN,
        (
            "Install a real agent-browser, build with local-browser, allow one loopback host:port.",
            "Serve a static page there, ask the agent to open it and snapshot it.",
            "Ask the agent to follow a link to a non-allowed host.",
        ),
        (
            "The allowed page loads and snapshots; the off-domain navigation is reset and refused.",
        ),
        owner_action="Install agent-browser on the QA machine and run on a built candidate.",
    ),
    Journey(
        "MVP4-N2",
        "screenshot with macOS Screen Recording consent",
        DEFINED_NOT_RUN,
        (
            "On macOS with a display, build with local-desktop, enable [capture] and list capture in [tools].optional.",
            "Without consent: request a screenshot and approve the Ask.",
            "Grant Screen Recording to the host app in System Settings, then repeat.",
        ),
        (
            "Without consent: an explicit missing-permission error and no file; consent is not requested by the tool.",
            "With consent: one file under the captures directory (0600), id and size reported, no attachment.",
        ),
        owner_action="macOS Screen Recording consent by an operator at a real display.",
    ),
    Journey(
        "MVP4-N3",
        "computer_use against a real window",
        DEFINED_NOT_RUN,
        (
            "Enable computer_use with one bundle id in window_allowlist; approve the Ask.",
            "Request one click inside the window, one outside it, and one in another app.",
        ),
        (
            "No native input backend ships: every action returns the explicit backend error and no input occurs.",
            "Once a backend ships: only the in-window action dispatches.",
        ),
        owner_action="Native macOS backend dependency review, then Accessibility consent and a real display.",
    ),
    Journey(
        "MVP4-N4",
        "screenshot sent to a remote provider",
        DEFINED_NOT_RUN,
        (
            "Set attach_images_to_provider = true against a remote provider and capture a screenshot of a synthetic window.",
        ),
        ("The image reaches the provider only after explicit operator opt-in and Ask approval.",),
        owner_action="Founder decision on whether remote-provider screenshots are allowed at all.",
    ),
    Journey(
        "MVP4-N5",
        "signed app consent prompts",
        DEFINED_NOT_RUN,
        (
            "Run the signed and notarized build and trigger the macOS consent prompts for screen and input.",
        ),
        ("Prompts name the signed app identity; consent persists across restarts.",),
        owner_action="Developer-ID signing and notarization by the owner.",
    ),
)


def find_problems(repo: Path, journeys: tuple[Journey, ...] = JOURNEYS) -> list[str]:
    """Return consistency problems; empty means the catalogue is sound."""
    problems: list[str] = []
    seen: set[str] = set()
    cache: dict[str, str] = {}
    for journey in journeys:
        if journey.id in seen:
            problems.append(f"{journey.id}: duplicate id")
        seen.add(journey.id)
        if journey.classification not in CLASSIFICATIONS:
            problems.append(f"{journey.id}: unknown classification")
        if not journey.steps or not journey.expected:
            problems.append(f"{journey.id}: steps and expected results required")
        if journey.classification == DEFINED_NOT_RUN:
            if not journey.owner_action:
                problems.append(f"{journey.id}: owner_action required")
            if journey.rust_tests:
                problems.append(f"{journey.id}: defined-not-run cites no tests")
        elif not journey.rust_tests:
            problems.append(f"{journey.id}: hermetic journey cites no test")
        for test in journey.rust_tests:
            if test.path not in cache:
                try:
                    cache[test.path] = (repo / test.path).read_text(encoding="utf-8")
                except OSError:
                    cache[test.path] = ""
            pattern = rf"\bfn {re.escape(test.name)}\s*\("
            if not re.search(pattern, cache[test.path]):
                problems.append(f"{journey.id}: {test.path}::{test.name} not found")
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
                "status": (
                    "not-run-here (cite Rust tests, run under cargo)"
                    if j.classification == RUNNABLE_HERMETIC
                    else "not-run (needs real display, consent or install)"
                ),
            }
            for j in journeys
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MVP 4.0 journey catalogue check")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    problems = find_problems(args.repo)
    print(json.dumps({"problems": problems, **report()}, sort_keys=True))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
