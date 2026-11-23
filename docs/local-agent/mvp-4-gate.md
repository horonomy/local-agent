# MVP 4.0 gate: consented browser and desktop journeys (HORO-2403)

Status: **not passed.** Nothing involving a real screen, a real browser or real
operator consent has been run, and none of it is claimed verified.

The journey catalogue is `scripts/local_agent/mvp4_journeys.py`. Run
`python3 -m unittest test_mvp4_journeys` from `scripts/local_agent` (or
`python3 scripts/local_agent/mvp4_journeys.py`) to check that every cited Rust
test still exists. That check proves catalogue consistency only; it executes no
journey. The Rust tests are run by the repository's normal `cargo nextest`
lane (restrict discovery with `--lib` or `--test <file_stem>`), not by this
script.

## Evidence types

- **CI-verified**: a Rust test cited by name, executed by CI on the candidate.
  Until that run is recorded on the candidate SHA the row reads "cited, not yet
  recorded".
- **hermetic-run**: executed locally against fakes or loopback fixtures with the
  result recorded. No row has this status yet.
- **defined-not-run**: steps and expected results are written; never executed.

## Checklist

| Criterion | Journey | Evidence type | Status | Owner action needed |
|---|---|---|---|---|
| Browser denied with no allowlist (standard `BrowserTool`, plus strict local profile) | MVP4-H1 | CI-verified (`browser.rs`, opt-in tools lane) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `tools_ext`: exit 0, 177 passed, 0 failed); not required-CI PASS | None |
| Browser stays in the allowed domain, reset on leaving (fixture.example hosts, fake agent-browser; not loopback) | MVP4-H2 | CI-verified (`browser.rs`, opt-in tools lane) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `tools_ext`: exit 0, 177 passed, 0 failed); not required-CI PASS | None |
| computer_use denied with empty `window_allowlist` | MVP4-H3 | hermetic (`computer_use.rs`, fake backend; feature `local-desktop`), CI job `test-local-desktop` | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `tools_desktop`: exit 0, 48 passed, 0 failed); not required-CI PASS | None. Local: `cargo test -p zeroclaw-tools --lib --features local-desktop -- computer_use capture` |
| Listed computer_use and capture forced Ask under Full | MVP4-H4 | CI-verified (`policy_engine.rs`) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `runtime_policy`: exit 0, 23 passed, 0 failed); not required-CI PASS | None |
| Capture disabled by default | MVP4-H5 | CI-verified (`scattered_types.rs`, opt-in tools lane) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `config_h5`: exit 0, 13 passed, 0 failed); not required-CI PASS | None |
| Listed capture tool needs Ask (policy engine only; the test does not load `[capture]` config) | MVP4-H6 | CI-verified (`policy_engine.rs`) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `runtime_policy`: exit 0, 23 passed, 0 failed); not required-CI PASS | None |
| No Image attachment by default | MVP4-H7 | CI-verified (`capture/tests.rs`, opt-in tools lane) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `tools_desktop`: exit 0, 48 passed, 0 failed); not required-CI PASS | None |
| On-demand MCP: no child until first call, reaped on idle | MVP4-H8 | CI-verified (`mcp_lazy_tests.rs`) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `tools_ext`: exit 0, 177 passed, 0 failed); not required-CI PASS | None |
| `local-agent-minimal` is exactly `agent-core` | MVP4-H9 | CI-verified (`tests/component/minimal_profile_feature_graph.rs`) | LOCAL-EQUIVALENT PASS at e7eb3d46e (set `minimal`: exit 0, 16 passed, 0 failed); not required-CI PASS | None |
| Catalogue citations resolve | all | hermetic-run (`test_mvp4_journeys`) | 8 Python tests pass locally; consistency only | None |
| Real agent-browser on a loopback page | MVP4-N1 | local-run (`tools::tests::browser_drives_a_real_agent_browser_through_the_registry`, ignored; `scripts/local_agent/browser_acceptance.sh`) | LOCAL-RUN PASS at head 1762c7981 plus unused-mut fix ad4993d9e (merged as e7eb3d46e); agent-browser 0.43.0 | None |
| Screenshot with macOS Screen Recording consent | MVP4-N2 | defined-not-run | NOT_VERIFIED. The packaged smoke wrote a local PNG and reported no permission refusal, but the PNG content was not inspected and the first-time consent prompt was never observed on this machine | Owner: confirm Screen Recording consent at a real display if a first-run prompt check is wanted |
| computer_use against a real window | MVP4-N3 | local-run (`tools::tests::computer_use_drives_a_real_window_through_the_registry`, ignored; `scripts/local_agent/desktop_acceptance.sh`) | LOCAL-RUN PASS at 5a338bc8f and at d78a168cd (`1 passed; 0 failed`, exit 0; macOS 27.0.1, Apple silicon, consents already held). That commit has git tree 95754b2d528c, identical to candidate d78a168cd, so the source tested is the candidate source. A later run at the literal d78a168cd commit id also passed (`1 passed; 0 failed`, exit 0). Before the overlay fix the same test failed twice (exit 101, "covered by another window") | None |
| Screenshot sent to a remote provider | MVP4-N4 | defined-not-run | DEFERRED. No MVP-4.0 criterion needs a remote transfer; screenshots stay local (`attach_images_to_provider = false`) and the smoke asserts typed text never reaches the provider | Founder decision on remote-provider screenshots (not required for 4.0) |
| Signed app consent prompts | MVP4-N5 | defined-not-run | BLOCKED. No Developer ID Application identity, no notarytool profile and no `APPLE_*` repository secrets exist; releases MVP 1.0-3.0 shipped unsigned under an earlier founder GO | Developer-ID signing and notarization, or a separate founder decision on an unsigned pre-release |
| Packaged binary drives a real window end to end (two legs: allowlisted, unlisted) | MVP4-S1 | local-run (`scripts/local_agent/desktop_smoke.py --binary <packaged zeroclaw>`) | LOCAL-RUN PASS on product d78a168cd, archive sha256 98fc245ab7ff891525a069172a48629a0103c1e0125a84b334ed6e61dbe02a95: approved leg `clicks=1 text=<typed>`, local PNG, no typed text in provider results; unlisted leg state unchanged; 5 provider requests and 4 approvals per leg, no timeout | None |
| Packaged binary golden journeys (granted, ungranted, provider_timeout, cancellation, recovery, policy_deny, policy_ask_denied, audit_record, managed_unavailable) | MVP4-G1 | local-run (`scripts/local_agent/golden_journey.py --binary <packaged zeroclaw>`) | LOCAL-RUN PASS 9/9 on product d78a168cd, same archive | None |

## Product and harness revisions

| Product SHA | Result | Harness revision |
|---|---|---|
| 374f7baa7 | N3 pass (`computer_use_drives_a_real_window_through_the_registry`, 1 passed) after the Notification Center overlay fix | `desktop_acceptance.sh` at that SHA |
| 5a338bc8f (merged as d78a168cd via PR #105; identical git tree 95754b2d528c) | `computer_use_macos` unit tests 4 passed; N3 pass; clippy `-D warnings` exit 0; independent review PASS (recorded on PR #105) | `desktop_acceptance.sh` at that SHA |
| d78a168cd | `zeroclaw-tools` lib suite 1546 passed, 0 failed, 3 ignored; packaged smoke PASS; golden journeys 9/9 PASS | `desktop_smoke.py` as first committed in 756e93b41 (file sha256 prefix 9f6d585a0311; earlier passing run), then as merged in PR #106 (final content at f390d5650, merge 4d555be9b; file sha256 prefix 930d8b5799ac), whose pass rule is stricter (later run on the same archive, also PASS) |
| bd2842e86 (`release/mvp-4.0` tip) | Release-candidate archive built from this commit, sha256 b2b2cd7a23b70c6e7e378424ffdb547d769b550a03d618141d9288f57ee0367c (`zeroclaw 0.8.7 (MVP-3.0-127-gbd2842e86)`; the version reads MVP-4.0 only once that tag exists): clean install, packaged smoke PASS (both legs, 5 requests and 4 approvals each, no timeout), golden journeys 9/9 PASS | `desktop_smoke.py` as merged in PR #106 |


Harness-only changes after d78a168cd (PR #106, merge 4d555be9b) alter no product
code; the first packaged binary was built from d78a168cd, and the release-candidate archive from bd2842e86 repeats the packaged checks.

The first packaged smoke run stalled for about 22 hours: after the leg deadline
the harness killed the agent and called an unbounded `waitpid` with the pty
still open. The maintained harness now logs every step with a timestamp, closes
the pty before a bounded reap, fails a leg that timed out, and ends the whole
run through a watchdog that kills spawned processes, removes private temporary
directories and exits 3.

## CI coverage notes

- Lane "Test (opt-in tools)" builds `tools-compat`, which includes
  `tools-external`; that compiles `browser`, `capture` and `CaptureConfig`.
  `local-browser` is not enabled by any CI job. `local-desktop` is built and
  tested by job `test-local-desktop` (Ubuntu and macOS); the real-window test
  is ignored there because hosted runners have no interactive desktop.
- H9 runs in CI via `cargo test ... --features local-agent-minimal --test component -- minimal_profile`.

## What this gate does not say

- The hermetic rows describe in-process guards tested with fakes. They say
  nothing about macOS behavior, real window geometry or a real agent-browser.
- The real-window result (N3) covers the macOS backend on one machine with
  consents already granted; it says nothing about Windows, Linux, Intel, other
  macOS versions or the consent prompts (see `computer-use.md`).
- Journey outputs, screenshots and logs must not be committed or exported
  (see `export-policy.md`).
