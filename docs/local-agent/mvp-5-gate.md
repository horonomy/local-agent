# MVP 5.0 gate: unattended and scheduled autonomy (HORO-2617)

Status: **not passed.** Local-equivalent evidence exists for the hermetic rows
(rows H10 to H12 at `a1649978b`, merged as `61f54231d`; the others at
`dd544648c`); the packaged-binary budgets, the desktop smoke on a release
candidate and the published-artifact checks have not been run. Nothing here is
required-CI PASS: hosted CI is unavailable (organisation Actions budget is
exhausted), so every result below is `LOCAL_EQUIVALENT`.

The catalogue is `scripts/local_agent/mvp5_journeys.py`. Run
`python3 -m unittest test_mvp5_journeys` from `scripts/local_agent` to check
that every cited Rust test, golden case and script still exists. That proves
catalogue consistency only; it executes no journey.

## Evidence types

- **hermetic**: a Rust test cited by name, or a golden journey run against a
  loopback scripted provider and a counting MCP fixture. No real model, no
  real network, no OS scheduler.
- **NOT_VERIFIED**: no evidence exists; the owner action is named.
- **DEFERRED**: out of scope for this gate until a founder decision makes it a
  release criterion.

## Checklist

| Criterion | Row | Evidence | Status (the commit tested is named in each cell) |
|---|---|---|---|
| Session state written atomically and privately | MVP5-H1 | Rust tests in `agent/history.rs` | Covered by `zeroclaw-runtime --lib`: 5949 passed, 0 failed, 9 ignored (LOCAL_EQUIVALENT) |
| `cron run-due` runs due jobs once under an exclusive lock, no listener | MVP5-H2 | Rust tests; golden `scheduled_due`, `scheduled_concurrent_once` | lib suite as above; both golden cases PASS on the packaged `dist` binary |
| Scheduled agent job bounded; policy denial not retried | MVP5-H3 | Rust tests; golden `scheduled_policy_deny` | lib suite as above; golden PASS |
| Retries spend one execution-tree budget | MVP5-H4 | Rust tests; golden `retry_budget_shared` | lib suite as above; golden PASS |
| Killed single-shot run resumes from a digest-only ledger | MVP5-H5 | Rust tests in `agent/progress_ledger.rs`; golden `crash_resume` | lib suite as above; golden PASS |
| Job claimed by a dead runner resumes once | MVP5-H6 | Rust tests in `cron/scheduler.rs`; golden `scheduled_crash_resume` | lib suite as above; golden PASS |
| Cost limit stops the run before the next provider call | MVP5-H7 | golden `cost_budget_stop` | PASS |
| Agent leaves no process behind in its own group (process half only) | MVP5-H8 | golden `exit_no_orphans` | PASS |
| `local-agent-minimal` stays exactly `agent-core` | MVP5-H9 | `tests/component/minimal_profile_feature_graph.rs` | NOT re-run at this SHA (a component test, not in `--lib`); passed for 4.0 |
| Background work stops with its parent: normal exit, SIGTERM, SIGKILL; processes and task rows (N1) | MVP5-H10 | Rust tests in `child_reaper.rs`; golden `background_no_orphans` (5 variants: foreground and backgrounded sleep) | PASS on a debug build of `714bbf8f6`. On a binary without the fix 5 of 5 variants failed: the unique sleep survived SIGTERM and SIGKILL and the task row stayed `running`. Rows now read `lost` after a kill or exit |
| Execution-tree budget survives a crash and resume; a ledger has one owner (N2) | MVP5-H11 | Rust tests in `progress_ledger.rs` and `execution_tree_budget.rs`; golden `budget_resume`, `concurrent_resume` | PASS (debug build of `714bbf8f6`; full lib suite 5968 passed at `a1649978b`). `budget_resume` failed on the old binary with 7 provider requests against a cap of 4. `concurrent_resume` also passed before: the CLI's config-state lock already refused a second process; the ledger lock is covered by Rust tests |
| A scheduled job cannot run a policy-denied tool, is not retried, delivers nothing and leaks no credential (N3) | MVP5-H12 | Rust tests in `turn/call_prep.rs` and `cron/scheduler.rs`; golden `scheduled_tool_deny` (one run per route: `http_request`, `web_fetch`, `shell` curl; positive control; whole-tree credential scan) | PASS (debug build of `714bbf8f6`). On the old binary the job kept asking the provider (5 requests) and a bare synthetic token reached `runtime-trace.jsonl` |
| Cumulative golden journeys (4.0's nine plus twelve new) | MVP5-G1 | `golden_journey.py --binary <packaged zeroclaw>` | **17 of 17 PASS** on the `dist` binary built from `dd544648c` (the 4.0 nine and eight of the new cases; the four newest cases `scheduled_tool_deny`, `budget_resume`, `concurrent_resume` and `background_no_orphans` were not run on it) (sha256 `fc2c11eae2ac779116071c0796c186785f1f03853e2106b51c0398f564e0b19d`, 19.6 MB). **21 of 21 PASS** on a debug build of `714bbf8f6` (the four new cases included); the packaged candidate from the current tip has not been run yet |
| Budgets: size, cold start, idle memory, listeners, idle tree | MVP5-B1 | `runtime_bench.py`, `process_tree_bench.py`, `listener_probe.py` | **NOISY, not a clean pass.** `runtime_bench` on the `dist` binary (sha256 `fc2c11eae2ac7791...`, built from `dd544648c`), 10 launches: size 20596304 B (19.6 MiB, budget 25 MB), cold start median 135 ms / p95 142 ms (budget 500 ms), idle RSS median 32.4 MB / p95 32.8 MB (budget 60 MB), listening sockets in tree: none. Every figure is within budget, but the batch ran under machine load 10.9 on 16 CPUs and the tool flagged it NOISY (exit 1), so none of it counts as a pass. `process_tree_bench` exit 0 with no failures. Stays NOISY until a quiet rerun on the intended distribution binary passes. The size is the unstripped `dist` file; the stripped release artifact is not yet measured |

## Not verified or deferred

| Row | What is missing | Owner action |
|---|---|---|
| MVP5-N4 | `max_actions_per_hour` is a **per-process** budget (founder decision D3). A scheduled job that starts a new process starts a new count. | Documented here; state it in operator documentation. |
| MVP5-N5 | Multi-hour soak, a real OS trigger, cloud-LLM nondeterminism, Linux, Windows, Intel. | DEFERRED: founder decision when any becomes a release criterion. |
| MVP5-N6 | Required hosted CI and signed builds. | DEFERRED: restore Actions budget; Developer-ID signing and notarization. |

## Known limits of the autonomy evidence

- Journey counts bind to tool names, not call identifiers, because MCP request
  ids restart per process.
- The kill in the crash journeys may land during the second call rather than
  between calls; the verdict uses totals and a provider hold for that reason.
- The agent exits on the default SIGTERM, so MCP child cleanup relies on
  stdin end-of-file.
- The ledger records digests only (tool name, argument hash, result hash,
  state); it never stores a prompt or an output.
- Interactive and channel runs have no progress ledger, so their budgets are
  not durable. Single-shot CLI runs and scheduled runs, the logical runs that
  can be resumed, are.
- The cleanup watchdog covers shell process groups and the task database.
  Stdio MCP and other children still rely on stdin end-of-file and
  `kill_on_drop`. A registered group is forgotten when it has no members (the
  watchdog checks every 2 seconds), so a recycled group id would need a pid wrap
  inside that window.
- A normal exit leaves a background task `lost`, not `cancelled`: the watchdog
  cannot tell a clean exit from a crash.
- A denial inside a delegated sub-turn, or of a deferred tool resolved late, is
  reported to the model and does not end the scheduled job; the tool still does
  not run.
- The scheduler stores a generic failure message for a failed job, so the denial
  is evidenced by the digest-only audit record, not the job output.
- The golden journeys ran on a binary built from `dd544648c`. Later commits
  (for example the formatting-only PR #120) need a rerun against the release
  candidate built from the promotion merge commit.

## Measured baseline of the local check set at `dd544648c`

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | exit 1 (4 hunks in code merged earlier). Fixed by PR #120, merged as `e206ceed4`; the local-CI recorder on that PR's head `46292c1ff` ran fmt, clippy and the lib test, all exit 0 |
| `cargo clippy -p zeroclaw-runtime --lib --tests -- -D warnings` | exit 0 |
| `cargo test -p zeroclaw-runtime --lib` | exit 0, 5949 passed, 0 failed, 9 ignored |
| `python3 -m unittest discover -s scripts/local_agent -p "test_*.py"` | exit 1, 178 tests: 3 failures and 1 error, all in `test_problem_ledger.py`, which calls `python3.13`; that interpreter is not installed on this machine. Fixed by PR #122 (`sys.executable`); the suite needs Python 3.10 or newer |

## Local check set at `a1649978b` (PR #125, merged as `61f54231d`)

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | exit 0 |
| `cargo clippy -p zeroclaw-runtime --lib --tests -- -D warnings` | exit 0 |
| `cargo test -p zeroclaw-runtime --lib` | exit 0, 5968 passed, 0 failed, 9 ignored |
| python check (`unittest discover`, 224 tests) | exit 0 |

## What this gate does not say

- It does not claim required-CI PASS.
- It does not cover a real OS scheduler, a real model, long soak, or any
  platform other than macOS on Apple silicon.
- It does not cover the packaged artifact: release candidate, clean install,
  desktop smoke and post-publication checks happen at release time.
