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
| Browser denied with no allowlist | MVP4-H1 | CI-verified (Rust tests in `browser.rs`) | Cited, not yet recorded on candidate | None |
| Browser stays in allowed loopback domain, reset on leaving | MVP4-H2 | CI-verified (`browser.rs`, fake agent-browser) | Cited, not yet recorded on candidate | None |
| computer_use denied with empty `window_allowlist` | MVP4-H3 | CI-verified (`computer_use.rs`, fake backend) | Cited, not yet recorded on candidate | None |
| computer_use and capture forced Ask under Full | MVP4-H4 | CI-verified (`policy_engine.rs`) | Cited, not yet recorded on candidate | None |
| Capture disabled by default | MVP4-H5 | CI-verified (`scattered_types.rs`) | Cited, not yet recorded on candidate | None |
| Capture enabled needs Ask | MVP4-H6 | CI-verified (`policy_engine.rs`) | Cited, not yet recorded on candidate | None |
| No Image attachment by default | MVP4-H7 | CI-verified (`capture/tests.rs`) | Cited, not yet recorded on candidate | None |
| On-demand MCP: no child until first call, reaped on idle | MVP4-H8 | CI-verified (`mcp_lazy_tests.rs`) | Cited, not yet recorded on candidate | None |
| `local-agent-minimal` is exactly `agent-core` | MVP4-H9 | CI-verified (`tests/component/minimal_profile_feature_graph.rs`) | Cited, not yet recorded on candidate | None |
| Catalogue citations resolve | all | hermetic-run (`test_mvp4_journeys`) | 7 Python tests pass locally; consistency only | None |
| Real agent-browser on a loopback page | MVP4-N1 | defined-not-run | Not run | Install agent-browser; run on built candidate |
| Screenshot with macOS Screen Recording consent | MVP4-N2 | defined-not-run | Not run | macOS Screen Recording consent at a real display |
| computer_use against a real window | MVP4-N3 | defined-not-run | Not run; no native backend ships, so it errors by design | Native macOS backend dependency review; Accessibility consent |
| Screenshot sent to a remote provider | MVP4-N4 | defined-not-run | Not run | Founder decision on remote-provider screenshots |
| Signed app consent prompts | MVP4-N5 | defined-not-run | Not run | Developer-ID signing and notarization |

## What this gate does not say

- The hermetic rows describe in-process guards tested with fakes. They say
  nothing about macOS behavior, real window geometry or a real agent-browser.
- `computer_use` has no native input backend (see `computer-use.md`), so it
  cannot be verified against a desktop regardless of consent.
- Journey outputs, screenshots and logs must not be committed or exported
  (see `export-policy.md`).
