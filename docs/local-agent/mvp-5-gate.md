# MVP 5.0 gate: unattended and scheduled autonomy (HORO-2617)

Status: **not passed.** Local-equivalent evidence exists for the hermetic rows
at `dd544648c`; the packaged-binary budgets, the desktop smoke on a release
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

| Criterion | Row | Evidence | Status at `dd544648c` |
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
| Cumulative golden journeys (4.0's nine plus eight new) | MVP5-G1 | `golden_journey.py --binary <packaged zeroclaw>` | **17 of 17 PASS** on the `dist` binary built from `dd544648c` (sha256 `fc2c11eae2ac779116071c0796c186785f1f03853e2106b51c0398f564e0b19d`, 19.6 MB) |
| Budgets: size, cold start, idle memory, listeners, idle tree | MVP5-B1 | `runtime_bench.py`, `process_tree_bench.py`, `listener_probe.py` | **NOISY, not a clean pass.** `runtime_bench` on the `dist` binary (sha256 `fc2c11eae2ac7791...`, built from `dd544648c`), 10 launches: size 20596304 B (19.6 MiB, budget 25 MB), cold start median 135 ms / p95 142 ms (budget 500 ms), idle RSS median 32.4 MB / p95 32.8 MB (budget 60 MB), listening sockets in tree: none. Every figure is within budget, but the batch ran under machine load 10.9 on 16 CPUs and the tool flagged it NOISY (exit 1), so none of it counts as a pass. `process_tree_bench` exit 0 with no failures. Stays NOISY until a quiet rerun on the intended distribution binary passes. The size is the unstripped `dist` file; the stripped release artifact is not yet measured |

## Not verified or deferred

| Row | What is missing | Owner action |
|---|---|---|
| MVP5-N1 | Background delegate task records and `cancel_all_background_tasks` on exit are not exercised. | **DEFERRED.** Trigger: delegate agents become part of an unattended 5.0 flow. Owner: Local Agent session. Then build a two-agent scripted-provider journey. |
| MVP5-N2 | The execution-tree budget is an in-memory counter that starts from the full limit in every process (code read of `execution_tree_budget.rs`, not a run), so a resumed run gets a fresh cap: the bound is per invocation. | **DEFERRED** as a carry-over. Trigger: a total cap across crash-resume becomes a requirement. Owner: Local Agent session. Then persist the spent count in the progress ledger. |
| MVP5-N3 | A tool denied by the policy gate in a scheduled job, with a digest-only audit record, is untested. | **DEFERRED.** Trigger: a scheduled job is allowed to call a policy-gated tool. Owner: Local Agent session. Then add a tool-denial variant of `scheduled_policy_deny` checking `policy-audit.jsonl`. |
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
- The golden journeys ran on a binary built from `dd544648c`. Later commits
  (for example the formatting-only PR #120) need a rerun against the release
  candidate built from the promotion merge commit.

## Measured baseline of the local check set at `dd544648c`

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | exit 1 (4 hunks in code merged earlier). Fixed by PR #120, merged as `e206ceed4`; the local-CI recorder on that PR's head `46292c1ff` ran fmt, clippy and the lib test, all exit 0 |
| `cargo clippy -p zeroclaw-runtime --lib --tests -- -D warnings` | exit 0 |
| `cargo test -p zeroclaw-runtime --lib` | exit 0, 5949 passed, 0 failed, 9 ignored |
| `python3 -m unittest discover -s scripts/local_agent -p "test_*.py"` | exit 1, 178 tests: 3 failures and 1 error, all in `test_problem_ledger.py`, which calls `python3.13`; that interpreter is not installed on this machine |

## What this gate does not say

- It does not claim required-CI PASS.
- It does not cover a real OS scheduler, a real model, long soak, or any
  platform other than macOS on Apple silicon.
- It does not cover the packaged artifact: release candidate, clean install,
  desktop smoke and post-publication checks happen at release time.
