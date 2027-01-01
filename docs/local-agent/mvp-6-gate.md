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
| Linux arm64 | PARTIAL (container lane; shipped binary NOT_VERIFIED, owner: Local Agent release session, trigger: a build host with more memory or a founder-decided lighter profile): the shipped build was killed at the final compile in a 7 GiB container; a labelled thin-LTO fallback passed golden 21/21 and first-use 28/28, see MVP6-E1 | Journeys can run in a Docker container with a labelled non-shipped fallback build; the shipped fat-LTO build was killed in a 7 GiB container (see MVP6-E1); desktop control is UNSUPPORTED on Linux (the only backend is `computer_use_macos.rs`). any fallback profile is labelled and is not the shipped binary. |
| macOS x86_64 | NOT_VERIFIED | No Intel hardware on this machine. Needs another host or session; until then it is labelled not tested. |
| Linux x86_64 | NOT_VERIFIED | Emulation at most; labelled not tested until a host exists. |
| Windows x86_64 | UNSUPPORTED | The background-work watchdog and the private-file mode for the ledger and session state are unix-only (`child_reaper.rs`, `progress_ledger.rs`), and the golden-journey harness is POSIX-only. Supporting Windows is a product change, not a test gap. |

## Checklist

| Criterion | Row | Evidence | Status |
|---|---|---|---|
| First-use journey needs no hand-edited undocumented config; no heavy runtime at idle; every permission prompt is actionable | MVP6-U1 (HORO-2410) | A pseudo-terminal journey on the packaged binary | PARTIAL (first-use clause LOCAL_EQUIVALENT_PASS only with a local Ollama present) at `f5db499d0` (macOS arm64): `first_use_journey.py` on the installed `local-agent-minimal` archive, 28 of 28 steps, `quickstart`, `doctor`, `status`, `agents list` exit 0, 0 leftover processes, no hand-edited config. These passes at `f5db499d0` ran on a Mac with a local Ollama, where the model prompt is a selector; the journey script at that commit stalled at the model prompt without it (8 of 28 steps in a Linux container, found 2026-12-03) and was fixed afterwards to handle both prompt shapes, so the no-Ollama first-use clause is evidenced only by the Linux run under E1 and is NOT_VERIFIED on a clean Mac (owner: Local Agent release session; trigger: a clean-Mac run without Ollama on the final candidate). The permission-prompt clause is NOT_VERIFIED in a pty (owner: Local Agent release session; trigger: before the final candidate, add a pty approval-prompt case; only the non-pty golden case `policy_ask_denied` covers it); the idle-resource clause is NOT_RUN (only no leftover process is checked, no measurement). Candidate not final |
| Clean install and uninstall, and reverse compatibility, on each supported target; unsupported targets labelled | MVP6-I1 (HORO-2411) | Install into a clean HOME, run journeys, uninstall, diff the file manifest | PARTIAL (macOS arm64 clause LOCAL_EQUIVALENT_PASS) at `f5db499d0`: archive verifies, `install_archive.py install` into a clean prefix matches the 7-file archive, uninstall restores the tree; `desktop`, `daemon`, `gateway`, `update` refusals exit 1 and create no config. The planned clean-HOME install is NOT_VERIFIED (a clean prefix was used; owner: Local Agent release session; trigger: rerun with a clean HOME on the final candidate). Reverse compatibility NOT_RUN; Linux arm64 NOT_RUN; other targets NOT_VERIFIED (owner: Local Agent release session; trigger: a host for that target is available). Candidate not final |
| Two builds of the same commit from different checkout paths give the same hash, or the difference is recorded and explained | MVP6-I2 (HORO-2411) | Two `dist` builds compared by sha256 | LOCAL_EQUIVALENT_PASS at `35b5f238a` (macOS arm64, `local-agent-minimal`): two cold builds from different checkout paths and target dirs (`i2-recheck/a/checkout-a/src` and `i2-recheck/b/checkout-b/src`), each `RUSTUP_TOOLCHAIN=1.98.0 cargo build --profile dist --target aarch64-apple-darwin --no-default-features --features local-agent-minimal -p zeroclaw`, produced the same sha256 `218e49d74905e79889ba22a0aac52805acd50fbda6b56a36f877a2e852eb20d5`; `cmp` exit 0. The earlier 47-byte difference at `d012a067f` did not recur here and its cause is not established. The integration tip has since advanced by script and docs changes only (commit `973463771` and this page). The recheck on the final promotion commit is NOT_VERIFIED (owner: Local Agent release session; trigger: before the founder release packet, and again if a later change touches the binary). |
| License obligations are met and discoverable in the archive; no unreviewed binary media, JSON or log artifacts | MVP6-L1 (HORO-2412) | `cargo deny check`; a third-party license bundle; a feature-scoped dependency list that equals the shipped feature closure | PARTIAL at `d012a067f`: `cargo deny --no-default-features --features local-agent-minimal --target aarch64-apple-darwin check advisories licenses` (rerun at `d012a067f`) reports licences ok and no vulnerabilities; the only advisories (RUSTSEC-2026-0543, RUSTSEC-2026-0555) are `chrono` and `chrono-tz` unmaintained, **accepted by the founder** (decision of 2026-11-29, recorded in HORO-2412, comment 31230) for the MVP 6.0 macOS arm64 minimal release candidate, limited to the dependency set reported at `d012a067f`. The final candidate is rechecked, and any new vulnerability or material change is escalated. The archive file list is checked at candidate packaging; that check is NOT_RUN. The acceptance is not a release decision. |
| Provenance and software bill of materials | MVP6-L2 (HORO-2412) | Checksums, a recorded build recipe and the dependency list. Hosted attestation and notarization are unavailable and are not claimed | PARTIAL (SBOM and licence bundle LOCAL_EQUIVALENT_PASS) at `5883d2a66` (branch `mvp-6.0/HORO-2412/feat/licence_sbom`, an ancestor of integration tip `88790c829`, the comparison point (the tip has since advanced); `git diff` between them at that point is empty for `Cargo.lock`, the root and `crates/*` `Cargo.toml` files and `dist/about.toml`, so the dependency inputs are the same, while 12 other files differ at that point and are not covered; macOS arm64 target `aarch64-apple-darwin`, `local-agent-minimal` profile): `python3 scripts/local_agent/generate_release_docs.py --out-dir <dir> --target aarch64-apple-darwin` exit 0 with the pinned tools `cargo-about` 0.9.3 (binary sha256 `a1a403501b5dbdc7e830bc97ae336345113043e7a648710986ee7d939c5d8107`) and `cargo-cyclonedx` 0.5.10 (binary sha256 `c44f4f5c48ef1950c42bd400d6f327a3c9ba4875aba5194364032f69b5fc2c25`), installed with `cargo install --locked` into an isolated development-tool directory. Output: `SBOM.cdx.json` (CycloneDX 1.5, 351 components, sha256 `54158e8d8c11eef19c960385688fd15da23384d1198620d0f3864fa1d9963230`) and `THIRD_PARTY_LICENSES.md` (sha256 `36adb925607a6eca104da8283680ed3313b0e14f7804e4f2eb075864530dfc18`; per-licence crate counts, 383 in total against 351 SBOM components; the reason for the difference is NOT_VERIFIED because the generator compares neither set: MIT 324, ISC 23, Unicode-3.0 19, Apache-2.0 8, BSD-3-Clause 6, CDLA-Permissive-2.0 1, MPL-2.0 1, Zlib 1). Generation fails when `cargo about` finds a crate whose licence expression the accepted list in `dist/about.toml` does not satisfy, so exit 0 covers the dependencies `cargo about` analysed for this profile and target (build and dev dependencies are excluded by its configuration); the generator does not compare the licence bundle's crate set with the SBOM, so that equality is NOT_VERIFIED. NOT_RUN: inclusion of both files in the archive at candidate packaging (`package_archive.py build --generated-dir`), a rerun on the final promotion commit, and a reproducibility comparison of two generations (owner: Local Agent release session; trigger: final candidate). Hosted attestation DEFERRED (owner: founder; trigger: hosted CI restored and verified by the owner). The record is not a release decision |
| Docs home is Local Agent, links and navigation resolve, no stale upstream commands or URLs outside attributed history, docs deploy cannot target the upstream site | MVP6-D1 (HORO-2435) | `cargo mdbook` build and the docs gates | PARTIAL (docs build LOCAL_EQUIVALENT_PASS; the build's internal link check passed) at `f5db499d0`: full `cargo run --release -p xtask --bin mdbook -- build` exit 0. Navigation resolution, no stale upstream URLs outside attributed history, and the docs-deploy-target clause are NOT_VERIFIED in this row (owner: Local Agent release session; trigger: MVP6-D2 gate test run, currently NOT_RUN; the stale-upstream scan exit 0 is recorded under E1). Candidate not final |
| A stale command, dead link, wrong docs URL, misconfigured CNAME and a navigation omission are each caught; attribution false positives controlled | MVP6-D2 (HORO-2436) | A gate test with deliberately stale fixtures | NOT_RUN |
| Offline-versus-local distinctions, no all-plugin compatibility claim, instructions reproduce with synthetic data | MVP6-D3 (HORO-2413) | Docs review against a local synthetic journey | NOT_RUN |
| Cumulative golden journeys, tool permissions, install and uninstall, failure handling, no-leak and adversarial cases on each supported target; failures classified accurately; no hidden unsupported-platform claim | MVP6-E1 (HORO-2414) | `golden_journey.py` and the new cases, per target | PARTIAL (golden clause LOCAL_EQUIVALENT_PASS) on macOS arm64 at `f5db499d0`: `golden_journey.py --case all` 21 of 21; `python3 scripts/ci/check_stale_upstream.py --root . --binary <installed binary>` exit 0. Linux arm64 (Docker, `rust:1.98-bookworm`, 7 GiB memory limit): the shipped fat-LTO `dist` build of `local-agent-minimal` at integration tip `9c9b315fc` was killed (signal 9, SIGKILL) at the final `zeroclaw` compile, so the shipped Linux binary is NOT_VERIFIED (owner: Local Agent release session; trigger: a build host with more memory, or a lighter shipped profile decided by the founder). A labelled fallback, not the shipped binary (built with `CARGO_PROFILE_DIST_LTO=thin CARGO_PROFILE_DIST_CODEGEN_UNITS=16 CARGO_BUILD_JOBS=2 cargo build --profile dist --no-default-features --features local-agent-minimal -p zeroclaw` (no `--locked`) in `rust:1.98-bookworm` on linux/arm64, 4 CPUs, `--memory 7g`; binary sha256 `63aedcf9c599ce3007fa233addfa260034ae55de9aab90164140d57cb5c6bb82`), built, `golden_journey.py --case all` passed 21 of 21 (after `apt-get install lsof` in the container; the stock image lacks it), the stale-upstream scan exited 0, and the fixed `first_use_journey.py` (PR #150 head `a688df915`, run on that script against the same binary) passed 28 of 28 with no Ollama, all LOCAL_EQUIVALENT_PASS for the fallback only (owner: Local Agent release session; trigger: a build host with more memory or a lighter shipped profile decided by the founder). desktop smoke is NOT_VERIFIED for the minimal archive (owner: founder; trigger: founder decision on the no-desktop minimal scope in the release packet; the archive was observed to lack `computer_use` and `capture`) |
| Independent release-candidate QA: READY_FOR_RELEASE only on actual evidence and approved scope; unresolved critical or high findings block | MVP6-Q1 (HORO-2415) | An independent session on the extracted archive | PARTIAL: one Claude subagent QA spawned by the MVP 6.0 release session with no conversation context beyond its brief (independent of the author's reasoning, not of the session; not the Codex hop) of the RC2 archive `local-agent-minimal-MVP-6.0-aarch64-apple-darwin.tar.gz` built at `f5db499d0` (archive checksum kept local per the rules above) reported `READY_WITH_CONDITIONS` and, in its own report, no critical or high findings. It observed: checksum and `package_archive.py verify` pass, 7 expected files, install/uninstall round trip, refusals exit 1, golden 21/21, and the first-use journey pass (with a local Ollama present on that host, see MVP6-U1). Open conditions, each NOT_VERIFIED or open with owner Local Agent release session unless stated: F2 the binary embeds the builder home path (725 `/Users/` lines; fix is path remapping, not applied; trigger: before the founder release packet); F1 upstream install-hint URLs remain in the binary (standard-build message plus unreachable update code; not applied; owner: founder; trigger: founder decision in the release packet); `locales fetch` is not refused in the minimal profile (it wrote a config directory on an unknown locale; a valid locale would fetch from upstream, not run; trigger: before the founder release packet), while `relay claim` with valid arguments is refused (the author re-ran it: exit 1, no config directory created; the QA's claim that it is not refused was wrong); `status` prints `Service: running` from the host's own service (trigger: document or fix before the founder release packet); `--version` reads `MVP-5.0-80-gf5db499d0` on an MVP 6.0 candidate (trigger: fixed when the build commit carries the MVP-6.0 tag or the describe source is corrected); notarization and quarantine handling for downloaded copies is undecided (owner: founder; trigger: release packet). The Codex QA hop is NOT_RUN (owner: founder; trigger: a Local Agent QA OS identity is created). The row is not READY_FOR_RELEASE |

## Scope decision of 2026-12-25: profile A only

Decided by the founder through the owner session on 2026-12-25 (recorded on HORO-2412). It supersedes
the one-distribution rule in the section below for MVP 6.0.

- **Shipped distribution: A.** `--no-default-features --features local-agent-minimal`. B
  (`local-browser`, `local-desktop`) is deferred to a later release. B rows, the real desktop drive and
  the macOS Accessibility and Screen Recording grants are `DEFERRED` (owner: founder; trigger: a later
  decision to ship B), not failing. MVP 6.0 needs no operating-system grants.
- **History kept.** The RC6 to RC10 evidence stands as recorded. The B archive built at `bf0eb848a`
  (called RC11 when it was prepared) is superseded and is not a release candidate.
- **Candidate to build: RC11-A,** on the final integration commit, with the post-RC10 fixes (#184, #185,
  #186, #181 and the cron run-due lock test fix #187, all merged). Evidence required before any readiness
  claim: first-use journey, installed language packs on the shipped binary, package, install, upgrade and
  uninstall in an isolated HOME, regression checks, and an independent QA session on the exact archive.
  Nothing is claimed until those rows have a command, the exact commit and a result.
- **Dependencies (state after #188, #192 and #193).** No exception is renewed or accepted.
  - `pin-utils` (RUSTSEC-2026-0441): the exception expired on 2026-12-06 and was retired (#192), not
    renewed. #188 made the IMAP client opt-in, so the A tree no longer contains `async-imap` or
    `pin-utils`; a build with `channel-email` or `tools-external` still does.
  - `chrono-tz` (RUSTSEC-2026-0555): removed from the A tree by #193, which replaced `cron` and
    `chrono-tz` with `croner` and `jiff`. One behavior change: a fixed-time job in a DST gap now runs
    once at the end of the gap instead of being skipped that day.
  - `chrono` (RUSTSEC-2026-0543): still used by about ten crates, so `cargo deny` on A still exits 1.
    No upgrade exists (all versions are affected). The founder decided on 2026-12-26 not to accept or
    suppress it, and later decided that dependency PRs are excluded from this work; the migration
    stays unstarted beyond #193 (owner: founder). The Security hold on #177 stays until that scan is
    green, and the Security job scans the workspace and the shipped profile separately since #194.
    This supersedes the 2026-11-29 acceptance recorded in the MVP6-L1 rows below, which stay as dated
    evidence.
- **Unchanged.** Release, tag, publication and promotion need the founder's separate approval; #163 stays
  a draft.

## Release scope and capability baseline (2026-12-24; distribution choice historical)

Decided by the owner's clarification of 2026-12-24 (recorded on HORO-2412). It restates the
existing product positioning; it is not a new direction. Local Agent keeps the capability baseline
of MVP 0.0 to 5.0: a smaller archive is not a smaller product.

The two distribution bullets below ("One distribution" and "A is the base profile") record the
2026-12-24 plan and are **historical**: for MVP 6.0 the 2026-12-25 decision above makes A the shipped
distribution and defers B. The excluded-functionality, shipped-capability and evidence bullets are
unchanged.

- **One distribution** (2026-12-24 plan, superseded for MVP 6.0 by the 2026-12-25 decision above; kept as
  history). B, `--no-default-features --features local-agent-minimal,local-browser,local-desktop`,
  was the feature set the MVP-4.0 and MVP-5.0 archives were built with. That plan was that, from RC11 on,
  candidates would be built and verified for B only.
- **A as the base profile (2026-12-24 plan, superseded for MVP 6.0; kept as history).** `local-agent-minimal`
  alone was the verification baseline for the no-inbound-surface claims and no release candidate was to be
  prepared for it. For MVP 6.0, A is the shipped distribution (RC11-A). The RC6 to RC10 evidence for A
  stays as recorded.
- **Intentionally excluded upstream functionality, unchanged:** the gateway, ACP bridge, messaging
  channels, daemon listeners, relay and enrollment, embedded web UI, voice wake, tunnels, the `service`
  commands, `update`, `locales fetch`, hardware flashing, and the desktop companion application
  (`zeroclaw desktop`, which needs the gateway).
- **Not excluded, shipped (2026-12-24 plan for B; historical for MVP 6.0):** the Agent Loop, tools under
  the policy gate, memory, MCP over stdio, Skills, browser automation (`browser`), scoped desktop input
  (`computer_use`), screenshot and recording (`capture`, all off until configured and granted), and
  diagnostics. The desktop companion application is a different thing from desktop interaction.
  **For MVP 6.0 (profile A, RC11-A)** the shipped list is the Agent Loop, tools under the policy gate,
  memory, MCP over stdio, Skills and diagnostics. `browser`, `computer_use` and `capture` come with the
  B features (`local-browser`, `local-desktop`) and are deferred with B.
- **Names.** `local-agent-minimal` names profile A, the MVP 6.0 distribution (the base profile in the earlier plan). The `local-agent-minimal-` archive and
  install-directory prefix is the name used since MVP 1.0 and is kept so upgrades and uninstalls keep
  working; it does not describe the contents. The README, the book introduction, Core Capabilities, the
  browser page, the profile page and the default feature set of `generate_release_docs.py` now say so.
- **Evidence stays honest.** The B results at RC9 and RC10 stand as `LOCAL_EQUIVALENT`. The real desktop
  drive was `NOT_VERIFIED` at RC10 (macOS Accessibility and Screen Recording were not granted to the
  hosting application). Since the 2026-12-25 decision it is `DEFERRED` with B (owner: founder; trigger: a
  later decision to ship B, then the grant and a rerun); MVP 6.0 needs no grant.

## Final candidate RC6 at `7c246002d` (macOS arm64, `local-agent-minimal`)

This section records the RC6 candidate. The older rows above keep their earlier
commit-specific evidence and are not rewritten. Every result below is
`LOCAL_EQUIVALENT`: the CodeQL checks passed on the merged PRs, the other hosted checks are unavailable under
the standing outage directive, and a local run is never reported as hosted CI passing. The archive checksum is kept local.
RC6 supersedes RC5 (`4ad1cd8d4`); the only code change between them is #164 (hardware refusals).

| Row | Result at `7c246002d` |
|---|---|
| MVP6-L1 | PARTIAL: `cargo deny --no-default-features --features local-agent-minimal --target aarch64-apple-darwin check advisories licenses` exits 1 with the summary `advisories FAILED, licenses ok`. The only two advisories in the log are `chrono` and `chrono-tz` unmaintained (RUSTSEC-2026-0543, RUSTSEC-2026-0555), the same two the founder accepted on 2026-11-29 (HORO-2412 comment 31230, see MVP6-L1 above). That acceptance was limited to the dependency set at `d012a067f`, and this candidate differs from it (for example the `serde` bump in #157), so its application here is NOT_VERIFIED until the founder confirms it (owner: founder; trigger: the release packet). The raw command still exits 1. |
| MVP6-L2 | PARTIAL: `generate_release_docs.py` ran twice into separate directories; `SBOM.cdx.json` and `THIRD_PARTY_LICENSES.md` are byte-identical across the two runs (reproducibility PASS). Both files are in the packaged archive (`package_archive.py build --generated-dir`; `package_archive.py verify` exit 0). The licence bundle and SBOM crate sets are still not compared (NOT_VERIFIED; owner: Local Agent release session; trigger: the generator gains the comparison). Hosted attestation stays DEFERRED (owner: founder; trigger: hosted CI restored and verified by the owner). |
| MVP6-E1 | PARTIAL: `golden_journey.py --case all` exit 0; `first_use_journey.py` exit 0; `python3 -m unittest discover -s scripts/local_agent` exit 0; `check_stale_upstream.py` exit 0; the binary embeds no builder home path. The minimal-profile component tests, the CLI-only component tests, clippy with `-D warnings`, the architecture tests, `cargo check` and `cargo fmt --check` exit 0 at `0ca3051cc`, the code head of #164 (only docs and the empty marker commit follow). Linux arm64 and other targets keep their earlier status. |
| MVP6-D1, MVP6-D2 | `check_stale_upstream.py` exit 0 on the tree; `cargo test --test architecture` exit 0 at `0ca3051cc` (it includes the CI runner label inventory). |
| MVP6-Q1 | PARTIAL: independent QA passes are recorded in HORO-2412. Pass 3 and pass 4 were run by reviewer `codex-qa-independent` (pass 4 on RC5: `READY_WITH_CONDITIONS`, 0 Critical or High). Pass 5 on RC6 was run by a fresh Claude subagent with no conversation context, reviewer `claude-subagent-qa-independent`: it is independent of the author's reasoning but not of the session, and it is not the Codex hop. The Codex run on RC6 produced no output and timed out, and a trivial Codex prompt also hung, so the Codex hop for RC6 is NOT_RUN (owner: founder, who can run the interactive Codex login if it is the cause; trigger: Codex responding again). Pass 5 result: `READY_WITH_CONDITIONS`, 0 Critical, High or Medium findings, no regression against pass 4. Rows 1 to 5 (archive integrity, clean HOME, product identity, refusals, local-only distinctions) PASS; row 6 (first-use and re-verifications) PASS with Low findings. The pass-4 Medium and Low findings are fixed: `hardware` (every subcommand), `peripheral flash`, `peripheral flash-nucleo` and `peripheral setup-uno-q` exit 1 with the profile refusal, create no files under an empty HOME, are marked unavailable or absent in help and are absent from the zsh, bash and fish completions; `peripheral list` and `peripheral add` still work. |

Open conditions after pass 5, none blocking (owner: Local Agent release session; trigger: the next MVP 6.x patch unless stated):

- Low: `peripheral --help` still describes flashing; `peripheral add` prints "Restart daemon to apply." although the profile has no daemon.
- Low: `doctor` exits 0 even when it reports no model provider configured.
- Low: `agents create foo` followed by `agent -a foo` fails with a `risk_profile` message that gives no next step.
- Low: `zeroclaw config list | head -1` aborts with exit 134 and a "Broken pipe" panic message; writing to a file works.
- Low: `doctor` runs host tools found on `PATH` to print their versions.
- Earlier recorded follow-ups: `doctor --help` and deprecated `onboard --help` wording, inherited channel setup surfaces, public-tunnel help text, `self-test --help` gateway wording, `channel doctor`, `channel send` and `auth email-login` guidance, `agents create` under a very long HOME.
- NOT_VERIFIED (owner: Local Agent release session): a live model-provider inference and a first-run `quickstart` in a terminal (trigger: a configured provider and a pty); the "Local Agent Interactive Mode" banner at runtime (the string is in the binary; trigger: a configured agent); leftover listeners and network traffic of the candidate on the QA host, because the QA host showed other sessions' processes and the QA did not capture traffic (trigger: a host with process and network capture); writes outside the QA directories (trigger: a QA run under a filesystem write monitor).
- `--version` reads `MVP-5.0-<n>-g<sha>` until an MVP-6.0 tag exists (fixed when the founder tags).

Not done, needs the founder's separate authorization (owner: founder): the promotion merge, the MVP-6.0 tag, publication, the post-release install and the real desktop smoke test. The milestone is not closed as fully passing.

## Candidates RC7 to RC9 (macOS arm64, two configurations)

RC6 above is immutable and keeps its own evidence. Independent QA on RC6 found that the
no-desktop minimal profile regressed capabilities that the MVP-4.0 and MVP-5.0 archives shipped
(`browser`, `computer_use`, `capture`), so two distributions were prepared and verified; the release
scope is decided in [Release scope and capability baseline](#release-scope-and-capability-baseline) (B):

- **A** `--no-default-features --features local-agent-minimal`.
- **B** `--no-default-features --features local-agent-minimal,local-browser,local-desktop` (the
  feature set the MVP-4.0 and MVP-5.0 archives were built with).

Code changes after RC6 landed through reviewed pull requests: #166 (RC7: peripheral help no longer
advertises flashing, broken-pipe exit, `doctor` no-provider guidance, `risk_profile` guidance),
#169 (RC8: `doctor` warns when a PATH tool's version check fails, `config schema` refused,
`self-test` help), #170 (RC9: agent edits work when the config directory path is too long for the
daemon socket). The RC9 code revision is `503949dc2`. Every result is `LOCAL_EQUIVALENT`; the
archive checksums are kept local.

| Row | Result at `503949dc2` |
|---|---|
| Build and package | A and B: `cargo build --profile dist --locked` for `aarch64-apple-darwin`, `package_archive.py build` and `verify`, `golden_journey.py --case all`, `first_use_journey.py`, `python3 -m unittest discover -s scripts/local_agent`, `check_stale_upstream.py`: all exit 0. The binary embeds no builder home path. SBOM and licence bundle are byte-identical across two generations. |
| MVP6-L1 | PARTIAL: `cargo deny ... check advisories licenses` exits 1 for A and B; the only advisories are `chrono` and `chrono-tz` unmaintained (RUSTSEC-2026-0543, RUSTSEC-2026-0555), the pair the founder accepted at `d012a067f`. Application to this dependency set is NOT_VERIFIED until the founder confirms (owner: founder; trigger: the release packet). |
| MVP6-D2 | `check_docs_navigation.py` and its mutation tests (#168) run in the docs gate; mutations are caught. |
| Lifecycle | A and B: clean-HOME install and uninstall restores the prefix, config is kept, an MVP-5.0 config is read by the candidate and a candidate-written config is read by MVP-5.0. The new installer refuses the MVP-5.0 archive because of libarchive extended headers (recorded follow-up, owner: Local Agent release session; trigger: the next MVP 6.x patch). Startup 0.01 to 0.2 s, 17 to 22 MB per light command. |
| MVP6-Q1 | PARTIAL: Codex QA (reviewer `codex-qa-independent`, fresh HOME) on RC7, RC8 and RC9 for A and B: `READY_WITH_CONDITIONS`, 0 Critical or High at each; individual QA rows are reported FAIL or NOT_VERIFIED on the recorded conditions below (for example local-only wording, completion-script dispatch cases, provider alias listing), so the row stays PARTIAL. The RC9 pass verified the long-path fix at 181 and 243 byte config directories and all earlier fixes. |
| Desktop (B) | Registration, defaults and the empty-window denial are verified. `desktop_smoke.py` exits 1 with `permission_missing` (macOS Accessibility and Screen Recording are not granted to the hosting application), so a real desktop drive is NOT_VERIFIED (owner: founder; trigger: the grant, then a rerun). |

The MVP6-D2 criterion row above (NOT_RUN) predates #168; the D2 evidence is this section's MVP6-D2 row (#168 merged, its mutation tests run in the docs gate). The criterion row is not rewritten.

Open conditions after RC9, none blocking (owner: Local Agent release session; trigger: the next MVP 6.x patch unless stated):

- Medium: `cron add --channel telegram` is accepted on the minimal profile (no delivery is attempted).
- Medium: `--log-level` help mentions a "capture layer".
- Medium: `providers list` prints nothing for configured aliases (also true of MVP-5.0, not a regression).
- Medium, B: the hidden `markdown-schema` command is advertised in completions and fails.
- Low, B: deprecated `onboard --help` still lists `tunnel` (public gateway exposure); the command itself is refused.
- Low: `security status` prints a gateway address and its help implies a default agent; `config` help prose mentions `schema`; `config complete` suggests `browser`, `computer_use` and `capture` keys in A; `self-test --help` wording; `help --help` is rejected; the completion script keeps dispatch cases for refused commands; translated help may still mention flashing.
- `web/` has a `react-router` high advisory in `npm audit --omit=dev`; the web UI is not in the minimal archive.
- NOT_VERIFIED: Linux, Windows and Intel macOS; live provider inference in a pty; the real desktop drive.

Not done, needs the founder's separate authorization (owner: founder): the dependency advisory acceptance, the promotion merge, the MVP-6.0 tag, publication, the post-release install and the real desktop smoke test.

## Candidate RC10 (macOS arm64, two configurations)

RC9 above is immutable and keeps its own evidence. #173 changed Rust (a progress-ledger lock retry:
a second run now waits up to 500 ms for the lock before reporting that a run is in progress) and
the Windows service smoke script, so RC9 evidence is not reused for the code: A and B were rebuilt
and re-verified. The RC10 code revision is `8b0871a67` (the integration tip after #171, #172 and
#173). Every result is `LOCAL_EQUIVALENT` unless it names hosted CI.

| Row | Result at `8b0871a67` |
|---|---|
| Build and package | A and B: `cargo build --profile dist --locked` for `aarch64-apple-darwin`, `package_archive.py build` and `verify`, `golden_journey.py --case all`, `first_use_journey.py`, `python3 -m unittest discover -s scripts/local_agent`, `check_stale_upstream.py`: all exit 0. No builder home path in the binary. SBOM and licence bundle are byte-identical across two generations. |
| Identity | A binary `246188801fc9d8362c6eab32d2ade7db1b34deea981ac20086a6ca0d24ec7699`, archive `d5650045d08c7d9627d97f760942e986d489a4e0db3fff5e85429596eee72589`. B binary `77628f79de6bd84ab41bdf632e1b28f6905a84412aa11706cbf1727cecb0f72c`, archive `47b2f7bd7457ddd9e324f128567539702b944565945b52f1564efb18c6620b99`. |
| MVP6-L1 | PARTIAL: `cargo deny ... check advisories licenses` exits 1 for A and B, only for `chrono` and `chrono-tz` unmaintained (RUSTSEC-2026-0543, RUSTSEC-2026-0555). Acceptance for this dependency set is NOT_VERIFIED until the founder decides (owner: founder; trigger: the release packet). |
| Lifecycle | A and B: clean-HOME install and uninstall restores the prefix and bin directory, config is kept, an MVP-5.0 config is read by the candidate and a candidate-written config is read by MVP-5.0; the new installer still refuses the MVP-5.0 archive (recorded). Startup 0.02 to 0.6 s, 17 to 22 MB per light command, no new process left behind (the count of `zeroclaw` processes on the host is unchanged before and after; a separate pre-existing `zeroclaw` listener on the host is not from this run). |
| MVP6-Q1 | PARTIAL: Codex QA (reviewer `codex-qa-independent`, fresh HOME) on A and B: `READY_WITH_CONDITIONS`, 0 Critical or High. A reports its local-only row as FAIL on Low wording (the `--help` text for log level mentions a capture layer; generated `markdown-help` keeps two upstream product names; deprecated onboarding and channel help keep inherited setup guidance); B reports the desktop and empty-allowlist rows NOT_VERIFIED. The ledger retry was observed: a lock held for 1 s gives `another run holds this progress ledger` after about 0.5 s with exit 1, and a lock released at 0.22 s lets the run proceed. The long config path fix was re-verified at 194 bytes (A) and 232 bytes (B); both QA runs observed the ledger refusal at about 0.5 s and the proceed-after-release case. |
| Desktop (B) | Defaults are off (browser automation, desktop control, capture, provider image attachment all `false`). `desktop_smoke.py` exits 1 with `permission_missing` (macOS Accessibility and Screen Recording are not granted to the hosting application), so the real desktop drive and the runtime empty-allowlist denial are NOT_VERIFIED (owner: founder; trigger: the grant, then a rerun). |
| Hosted CI at `8b0871a67` | Windows Service Smoke, Parallel Runtime Test, Test Windows task-owner recovery, CodeQL, Code Analysis, npm Dependency Review and Validate PR title: success. Security: failure in the step `Refresh and validate maintenance advisory scope`; the job log reports the exception expired or outside its approved expiry window, and `scripts/ci/dependency_risk_guard.py` hard-codes a single exception (RUSTSEC-2026-0441, `pin-utils` via `async-imap`, expiry 2026-12-06), so that exception is the inferred cause (extending it or removing `async-imap` is a founder decision). CI Required Gate: failure, only because it aggregates Security. PR Path Labeler, PR Size Labeler and PR Risk Report: `startup_failure` with no jobs; cause not visible from the repository (owner: organisation Actions settings). |
| Web advisory | #172 cleared the two high npm findings (`ws`, `react-router`). Two moderate findings remain and need a breaking upgrade (separate decision). This supersedes the RC9 note about a `react-router` high advisory. |

Open conditions after RC10, none blocking, are the RC9 list above (Medium: `cron add --channel telegram`
accepted, `providers list` alias listing, B `markdown-schema` completion; Low: inherited help and
wording items), plus the new Low wording items listed in the QA row.

Still NOT_VERIFIED: Linux, Windows and Intel macOS on a physical host (hosted x86_64 Linux and Windows build and test jobs pass); live provider inference in a pty; the real desktop drive.

Not done, needs the founder's separate authorization (owner: founder): the dependency advisory decisions (chrono, `pin-utils` exception), the promotion merge, the MVP-6.0 tag, publication, the post-release install and the real desktop smoke test.

## Rules for this page

- A row moves to `PASS` only with the command, the exact commit tested and the
  result in the cell. A skipped row stays `NOT_RUN`.
- A deferred or simplified criterion is recorded with its owner and trigger,
  reported as `DEFERRED` or `NOT_VERIFIED`, and the milestone is not closed as
  fully passing while one remains.
- The release-candidate archive checksum is kept local. No screenshots, logs,
  traces or JSON evidence are uploaded; only sanitized text lands here.
