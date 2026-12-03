# MVP 6.0 gate: cross-platform productization and independent release QA (HORO-2375)

Status: **in progress.** Every criterion and every support-matrix cell is listed
with its true status; local results so far are `LOCAL_EQUIVALENT_PASS` or partial
and none is a required-CI `PASS`.
Nothing here is required-CI PASS: hosted CI is unavailable (per the owner directive for
the horonomy organisation), so every future result is `LOCAL_EQUIVALENT`.
MVP 6.0 produces a release candidate. It does not publish, tag or release.
That needs the founder's separate approval.

## Evidence types

- **local**: run on this macOS arm64 machine against the packaged archive.
- **container**: run inside a Linux arm64 container on this machine. It is
  labelled as container evidence and is never reported as real hardware.
- **NOT_RUN**: planned, not executed.
- **NOT_VERIFIED**: no evidence exists; the owner action is named.
- **UNSUPPORTED**: the product does not provide the capability on that target,
  so the target is labelled unsupported instead of tested. A cell is never
  `PASS` by being skipped.

## Support matrix (HORO-2411, HORO-2414)

The ticket asks for a clear supported matrix and says unsupported targets are
tested or explicitly labelled. The starting statuses below come from reading
the repository; each is rechecked when its row runs.

| Target | Status | Basis and owner action |
|---|---|---|
| macOS arm64 | PARTIAL: local runs recorded in the criteria rows below at `f5db499d0` (U1, I1, D1, E1), `35b5f238a` (I2) and `d012a067f` (L1); final candidate NOT_RUN (supported, local) | Everything can run here: build, packager, install and uninstall, golden journeys, desktop smoke, benches. |
| Linux arm64 | NOT_RUN (supported, container) | Build and journeys can run in a Docker container; desktop control is UNSUPPORTED on Linux (the only backend is `computer_use_macos.rs`). A fat-LTO build may exceed the container's 8 GB; any fallback profile is labelled and is not the shipped binary. |
| macOS x86_64 | NOT_VERIFIED | No Intel hardware on this machine. Needs another host or session; until then it is labelled not tested. |
| Linux x86_64 | NOT_VERIFIED | Emulation at most; labelled not tested until a host exists. |
| Windows x86_64 | UNSUPPORTED | The background-work watchdog and the private-file mode for the ledger and session state are unix-only (`child_reaper.rs`, `progress_ledger.rs`), and the golden-journey harness is POSIX-only. Supporting Windows is a product change, not a test gap. |

## Checklist

| Criterion | Row | Evidence | Status |
|---|---|---|---|
| First-use journey needs no hand-edited undocumented config; no heavy runtime at idle; every permission prompt is actionable | MVP6-U1 (HORO-2410) | A pseudo-terminal journey on the packaged binary | PARTIAL (first-use clause LOCAL_EQUIVALENT_PASS) at `f5db499d0` (macOS arm64): `first_use_journey.py` on the installed `local-agent-minimal` archive, 28 of 28 steps, `quickstart`, `doctor`, `status`, `agents list` exit 0, 0 leftover processes, no hand-edited config. These passes at `f5db499d0` ran on a Mac with a local Ollama, where the model prompt is a selector; the journey script at that commit stalled at the model prompt without it (8 of 28 steps in a Linux container, found 2026-12-03) and was fixed afterwards to handle both prompt shapes, so the no-Ollama first-use clause is evidenced only by the Linux run under E1 and is NOT_VERIFIED on a clean Mac. The permission-prompt clause is NOT_VERIFIED in a pty (owner: Local Agent release session; trigger: before the final candidate, add a pty approval-prompt case; only the non-pty golden case `policy_ask_denied` covers it); the idle-resource clause is NOT_RUN (only no leftover process is checked, no measurement). Candidate not final |
| Clean install and uninstall, and reverse compatibility, on each supported target; unsupported targets labelled | MVP6-I1 (HORO-2411) | Install into a clean HOME, run journeys, uninstall, diff the file manifest | PARTIAL (macOS arm64 clause LOCAL_EQUIVALENT_PASS) at `f5db499d0`: archive verifies, `install_archive.py install` into a clean prefix matches the 7-file archive, uninstall restores the tree; `desktop`, `daemon`, `gateway`, `update` refusals exit 1 and create no config. The planned clean-HOME install is NOT_VERIFIED (a clean prefix was used; owner: Local Agent release session; trigger: rerun with a clean HOME on the final candidate). Reverse compatibility NOT_RUN; Linux arm64 NOT_RUN; other targets NOT_VERIFIED (owner: Local Agent release session; trigger: a host for that target is available). Candidate not final |
| Two builds of the same commit from different checkout paths give the same hash, or the difference is recorded and explained | MVP6-I2 (HORO-2411) | Two `dist` builds compared by sha256 | LOCAL_EQUIVALENT_PASS at `35b5f238a` (macOS arm64, `local-agent-minimal`): two cold builds from different checkout paths and target dirs (`i2-recheck/a/checkout-a/src` and `i2-recheck/b/checkout-b/src`), each `RUSTUP_TOOLCHAIN=1.98.0 cargo build --profile dist --target aarch64-apple-darwin --no-default-features --features local-agent-minimal -p zeroclaw`, produced the same sha256 `218e49d74905e79889ba22a0aac52805acd50fbda6b56a36f877a2e852eb20d5`; `cmp` exit 0. The earlier 47-byte difference at `d012a067f` did not recur here and its cause is not established. The integration tip has since advanced by script and docs changes only (commit `973463771` and this page). The recheck on the final promotion commit is NOT_VERIFIED (owner: Local Agent release session; trigger: before the founder release packet, and again if a later change touches the binary). |
| License obligations are met and discoverable in the archive; no unreviewed binary media, JSON or log artifacts | MVP6-L1 (HORO-2412) | `cargo deny check`; a third-party license bundle; a feature-scoped dependency list that equals the shipped feature closure | PARTIAL at `d012a067f`: `cargo deny --no-default-features --features local-agent-minimal --target aarch64-apple-darwin check advisories licenses` (rerun at `d012a067f`) reports licences ok and no vulnerabilities; the only advisories (RUSTSEC-2026-0543, RUSTSEC-2026-0555) are `chrono` and `chrono-tz` unmaintained, **accepted by the founder** (decision of 2026-11-29, recorded in HORO-2412, comment 31230) for the MVP 6.0 macOS arm64 minimal release candidate, limited to the dependency set reported at `d012a067f`. The final candidate is rechecked, and any new vulnerability or material change is escalated. The archive file list is checked at candidate packaging; that check is NOT_RUN. The acceptance is not a release decision. |
| Provenance and software bill of materials | MVP6-L2 (HORO-2412) | Checksums, a recorded build recipe and the dependency list. Hosted attestation and notarization are unavailable and are not claimed | NOT_RUN; hosted attestation DEFERRED (owner: founder; trigger: hosted CI restored and verified by the owner) |
| Docs home is Local Agent, links and navigation resolve, no stale upstream commands or URLs outside attributed history, docs deploy cannot target the upstream site | MVP6-D1 (HORO-2435) | `cargo mdbook` build and the docs gates | PARTIAL (docs build LOCAL_EQUIVALENT_PASS; the build's internal link check passed) at `f5db499d0`: full `cargo run --release -p xtask --bin mdbook -- build` exit 0. Navigation resolution, no stale upstream URLs outside attributed history, and the docs-deploy-target clause are NOT_VERIFIED in this row (owner: Local Agent release session; trigger: MVP6-D2 gate test run, currently NOT_RUN; the stale-upstream scan exit 0 is recorded under E1). Candidate not final |
| A stale command, dead link, wrong docs URL, misconfigured CNAME and a navigation omission are each caught; attribution false positives controlled | MVP6-D2 (HORO-2436) | A gate test with deliberately stale fixtures | NOT_RUN |
| Offline-versus-local distinctions, no all-plugin compatibility claim, instructions reproduce with synthetic data | MVP6-D3 (HORO-2413) | Docs review against a local synthetic journey | NOT_RUN |
| Cumulative golden journeys, tool permissions, install and uninstall, failure handling, no-leak and adversarial cases on each supported target; failures classified accurately; no hidden unsupported-platform claim | MVP6-E1 (HORO-2414) | `golden_journey.py` and the new cases, per target | PARTIAL (golden clause LOCAL_EQUIVALENT_PASS) on macOS arm64 at `f5db499d0`: `golden_journey.py --case all` 21 of 21; `python3 scripts/ci/check_stale_upstream.py --root . --binary <installed binary>` exit 0. Linux arm64 (Docker, `rust:1.98-bookworm`, 7 GiB memory limit): the shipped fat-LTO `dist` build of `local-agent-minimal` at integration tip `9c9b315fc` was killed (signal 9, SIGKILL) at the final `zeroclaw` compile, so the shipped Linux binary is NOT_VERIFIED. A labelled fallback, not the shipped binary (`CARGO_PROFILE_DIST_LTO=thin`, codegen-units 16, binary sha256 `63aedcf9c599ce3007fa233addfa260034ae55de9aab90164140d57cb5c6bb82`), built, `golden_journey.py --case all` passed 21 of 21 (after installing `lsof` in the image), the stale-upstream scan exited 0, and the fixed `first_use_journey.py` (merged after `9c9b315fc`) passed 28 of 28 with no Ollama, all LOCAL_EQUIVALENT_PASS for the fallback only (owner: Local Agent release session; trigger: a build host with more memory or a lighter shipped profile decided by the founder). desktop smoke is NOT_VERIFIED for the minimal archive (owner: founder; trigger: founder decision on the no-desktop minimal scope in the release packet; the archive was observed to lack `computer_use` and `capture`) |
| Independent release-candidate QA: READY_FOR_RELEASE only on actual evidence and approved scope; unresolved critical or high findings block | MVP6-Q1 (HORO-2415) | An independent session on the extracted archive | PARTIAL: one independent Claude subagent QA (not the Codex hop) of the RC2 archive `local-agent-minimal-MVP-6.0-aarch64-apple-darwin.tar.gz` (sha256 `d64b3b2172ec8942eb12c62887d7fc84e080f523a71f92e11e99413435ec423b`, built at `f5db499d0`) returned `READY_WITH_CONDITIONS`, no critical or high findings: checksum and `package_archive.py verify` pass, 7 expected files, install/uninstall round trip, refusals exit 1, golden 21/21, first-use journey pass. Open conditions: F2 the binary embeds the builder home path (725 `/Users/` lines; fix is path remapping, not applied); F1 upstream install-hint URLs remain in the binary (standard-build message plus unreachable update code; not applied, a product decision); `locales fetch` is not refused in the minimal profile (it wrote a config directory on an unknown locale; a valid locale would fetch from upstream, not run), while `relay claim` with valid arguments is refused, exit 1, no config created (the QA's relay claim was checked and is wrong); `status` prints `Service: running` from the host's own service; `--version` reads `MVP-5.0-80-gf5db499d0`; notarization and quarantine handling for downloaded copies is undecided. The Codex QA hop is NOT_RUN (owner: founder; trigger: a Local Agent QA OS identity is created). The row is not READY_FOR_RELEASE |

## Rules for this page

- A row moves to `PASS` only with the command, the exact commit tested and the
  result in the cell. A skipped row stays `NOT_RUN`.
- A deferred or simplified criterion is recorded with its owner and trigger,
  reported as `DEFERRED` or `NOT_VERIFIED`, and the milestone is not closed as
  fully passing while one remains.
- The release-candidate archive checksum is kept local. No screenshots, logs,
  traces or JSON evidence are uploaded; only sanitized text lands here.
