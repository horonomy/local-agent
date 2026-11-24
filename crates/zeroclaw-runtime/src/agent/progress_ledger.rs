//! Digest-only progress ledger for crash-safe resume of a single-shot run.
//!
//! A run killed mid-way leaves a ledger beside it: one JSON line per tool call
//! with only the tool name, a digest of the arguments, and a digest of the
//! result. Never the arguments or the output. A rerun of the same prompt with
//! the same ledger skips calls that already completed (the model is told so and
//! must continue from there) and never re-runs a call that started but did not
//! finish, because its effect is unknown. A call that is not in the ledger runs
//! normally. The check sits after the policy gate, so a denied call stays
//! denied.
//!
//! The ledger is deleted when the run finishes successfully, so a later run of
//! the same prompt starts fresh.

use std::collections::{HashMap, VecDeque};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use anyhow::{Result, bail};
use sha2::{Digest, Sha256};
use tokio::task_local;

use crate::security::policy_contract::args_sha256;

const LEDGER_VERSION: u32 = 1;

/// What the model is told when a call is skipped because it already completed.
pub const ALREADY_EXECUTED_NOTICE: &str = "This call already ran in an earlier attempt of this \
run, and its output was not kept. Do not repeat it; continue with the remaining steps.";

/// What the model is told when a call ran in an earlier attempt and failed.
pub const FAILED_EARLIER_NOTICE: &str = "This call ran in an earlier attempt of this run and \
FAILED, so it was not run again automatically. Retry it only if its effect is still needed.";

/// What the model is told when a call started in an earlier attempt that
/// stopped before it finished.
pub const OUTCOME_UNKNOWN_NOTICE: &str = "This call was started in an earlier attempt that \
stopped before it finished, so whether it took effect is unknown and it was not run again. \
Check its effect before retrying it.";

/// What the executor should do with a call.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LedgerDecision {
    /// Not seen before: run it, then call [`ProgressLedger::complete`].
    Execute(CallHandle),
    /// Completed in an earlier attempt: do not run it.
    AlreadyExecuted,
    /// Ran in an earlier attempt and reported failure: do not run it blindly.
    FailedEarlier,
    /// Started in an earlier attempt and never finished: do not run it.
    OutcomeUnknown,
}

/// Identifies a started call so its completion can be recorded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CallHandle {
    tool: String,
    args_sha256: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PastState {
    Completed,
    Failed,
    Unfinished,
}

#[derive(Debug)]
struct Inner {
    file: std::fs::File,
    /// Calls recorded by earlier attempts, not yet matched in this attempt.
    past: HashMap<(String, String), VecDeque<PastState>>,
}

/// An append-only, digest-only record of tool calls for one run.
#[derive(Debug)]
pub struct ProgressLedger {
    path: PathBuf,
    inner: Mutex<Inner>,
}

task_local! {
    // `None` is an explicit "no ledger here": a nested run scopes it so it
    // never reads or writes its parent's ledger.
    static ACTIVE_PROGRESS_LEDGER: Option<Arc<ProgressLedger>>;
}

impl ProgressLedger {
    /// Open or create the ledger at `path` for a run whose prompt is `prompt`.
    /// An existing ledger for a different prompt is refused, never reused.
    pub fn open(path: &Path, prompt: &str) -> Result<Self> {
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        let prompt_sha256 = hex::encode(Sha256::digest(prompt.as_bytes()));
        let mut past: HashMap<(String, String), VecDeque<PastState>> = HashMap::new();
        let existing = match std::fs::read_to_string(path) {
            Ok(text) => Some(text),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
            Err(error) => return Err(error.into()),
        };
        let mut needs_header = true;
        if let Some(text) = existing {
            for line in text.lines() {
                // A torn last line (the run was killed mid-write) is ignored.
                let Ok(record) = serde_json::from_str::<serde_json::Value>(line) else {
                    continue;
                };
                if record.get("header").and_then(serde_json::Value::as_bool) == Some(true) {
                    needs_header = false;
                    if record
                        .get("prompt_sha256")
                        .and_then(serde_json::Value::as_str)
                        != Some(prompt_sha256.as_str())
                    {
                        bail!(
                            "progress ledger belongs to a different prompt; refusing to reuse it"
                        );
                    }
                    continue;
                }
                let (Some(tool), Some(args), Some(state)) = (
                    record.get("tool").and_then(serde_json::Value::as_str),
                    record
                        .get("args_sha256")
                        .and_then(serde_json::Value::as_str),
                    record.get("state").and_then(serde_json::Value::as_str),
                ) else {
                    continue;
                };
                let key = (tool.to_string(), args.to_string());
                match state {
                    "started" => past
                        .entry(key)
                        .or_default()
                        .push_back(PastState::Unfinished),
                    "completed" => {
                        // The completion belongs to the oldest unfinished start of this call.
                        let succeeded = record
                            .get("success")
                            .and_then(serde_json::Value::as_bool)
                            .unwrap_or(false);
                        if let Some(slot) = past
                            .entry(key)
                            .or_default()
                            .iter_mut()
                            .find(|s| **s == PastState::Unfinished)
                        {
                            *slot = if succeeded {
                                PastState::Completed
                            } else {
                                PastState::Failed
                            };
                        }
                    }
                    _ => {}
                }
            }
        }

        let mut options = std::fs::OpenOptions::new();
        options.create(true).append(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(path)?;
        if needs_header {
            let header = serde_json::json!({
                "header": true,
                "version": LEDGER_VERSION,
                "prompt_sha256": prompt_sha256,
            });
            writeln!(file, "{header}")?;
            file.sync_data()?;
        }
        Ok(Self {
            path: path.to_path_buf(),
            inner: Mutex::new(Inner { file, past }),
        })
    }

    /// Decide what to do with a call that already passed the policy gate, and
    /// record that it started. Only digests are written.
    pub fn begin(&self, tool: &str, arguments: &serde_json::Value) -> Result<LedgerDecision> {
        let digest = args_sha256(arguments);
        let key = (tool.to_string(), digest.clone());
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(state) = inner.past.get_mut(&key).and_then(VecDeque::pop_front) {
            return Ok(match state {
                PastState::Completed => LedgerDecision::AlreadyExecuted,
                PastState::Failed => LedgerDecision::FailedEarlier,
                PastState::Unfinished => LedgerDecision::OutcomeUnknown,
            });
        }
        let record = serde_json::json!({
            "tool": tool,
            "args_sha256": digest,
            "state": "started",
        });
        writeln!(inner.file, "{record}")?;
        inner.file.sync_data()?;
        Ok(LedgerDecision::Execute(CallHandle {
            tool: tool.to_string(),
            args_sha256: digest,
        }))
    }

    /// Record that a started call finished, with whether it succeeded and a
    /// digest of its output.
    pub fn complete(&self, call: &CallHandle, output: &str, success: bool) -> Result<()> {
        let record = serde_json::json!({
            "tool": call.tool,
            "args_sha256": call.args_sha256,
            "state": "completed",
            "success": success,
            "result_sha256": hex::encode(Sha256::digest(output.as_bytes())),
        });
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        writeln!(inner.file, "{record}")?;
        inner.file.sync_data()?;
        Ok(())
    }

    /// The run finished successfully: remove the ledger so a later run of the
    /// same prompt starts fresh.
    pub fn finish(&self) {
        let _ = std::fs::remove_file(&self.path);
    }

    /// Run `future` with `ledger` as the active ledger for tool calls in it;
    /// `None` shadows any enclosing ledger so a nested run is isolated from it.
    pub async fn scope<F: std::future::Future>(ledger: Option<Arc<Self>>, future: F) -> F::Output {
        ACTIVE_PROGRESS_LEDGER.scope(ledger, future).await
    }

    /// The ledger for the current run, if one is active.
    ///
    /// Known limit: tool work moved onto a separately spawned task (delegate
    /// workers, background jobs) does not see the task-local, so those calls
    /// are neither skipped nor recorded.
    #[must_use]
    pub fn current() -> Option<Arc<Self>> {
        ACTIVE_PROGRESS_LEDGER.try_with(Clone::clone).ok().flatten()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn args(command: &str) -> serde_json::Value {
        serde_json::json!({ "command": command })
    }

    #[test]
    fn a_fresh_run_executes_and_records_only_digests() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let ledger = ProgressLedger::open(&path, "do the thing").unwrap();

        let LedgerDecision::Execute(call) = ledger
            .begin("shell", &args("echo SECRET-PLAINTEXT-ARGUMENT"))
            .unwrap()
        else {
            panic!("a new call must execute");
        };
        ledger
            .complete(&call, "SECRET-PLAINTEXT-OUTPUT", true)
            .unwrap();

        let bytes = std::fs::read_to_string(&path).unwrap();
        assert!(!bytes.contains("SECRET-PLAINTEXT-ARGUMENT"));
        assert!(!bytes.contains("SECRET-PLAINTEXT-OUTPUT"));
        assert!(!bytes.contains("do the thing"));
        for line in bytes.lines() {
            let record: serde_json::Value = serde_json::from_str(line).unwrap();
            for forbidden in ["args", "arguments", "output", "result", "prompt"] {
                assert!(
                    record.get(forbidden).is_none(),
                    "forbidden key {forbidden} in {line}"
                );
            }
        }
        assert!(bytes.contains("\"result_sha256\""));
    }

    #[cfg(unix)]
    #[test]
    fn the_ledger_file_is_private() {
        use std::os::unix::fs::PermissionsExt;
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        ProgressLedger::open(&path, "p").unwrap();
        assert_eq!(
            std::fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }

    #[test]
    fn a_resumed_run_skips_completed_calls_and_never_reruns_unfinished_ones() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let first = ProgressLedger::open(&path, "prompt").unwrap();
            let LedgerDecision::Execute(done) = first.begin("shell", &args("one")).unwrap() else {
                panic!()
            };
            first.complete(&done, "out", true).unwrap();
            // Started, then the process died before completing.
            assert!(matches!(
                first.begin("shell", &args("two")).unwrap(),
                LedgerDecision::Execute(_)
            ));
        }

        let resumed = ProgressLedger::open(&path, "prompt").unwrap();
        assert_eq!(
            resumed.begin("shell", &args("one")).unwrap(),
            LedgerDecision::AlreadyExecuted
        );
        assert_eq!(
            resumed.begin("shell", &args("two")).unwrap(),
            LedgerDecision::OutcomeUnknown
        );
        // A call the earlier attempt never made runs normally.
        assert!(matches!(
            resumed.begin("shell", &args("three")).unwrap(),
            LedgerDecision::Execute(_)
        ));
        // Each past record is consumed once: the same call again is fresh.
        assert!(matches!(
            resumed.begin("shell", &args("one")).unwrap(),
            LedgerDecision::Execute(_)
        ));
    }

    #[test]
    fn a_call_that_failed_earlier_is_reported_as_failed_not_as_done() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let first = ProgressLedger::open(&path, "prompt").unwrap();
            let LedgerDecision::Execute(call) = first.begin("shell", &args("boom")).unwrap() else {
                panic!()
            };
            first.complete(&call, "exit 1", false).unwrap();
        }
        let resumed = ProgressLedger::open(&path, "prompt").unwrap();
        assert_eq!(
            resumed.begin("shell", &args("boom")).unwrap(),
            LedgerDecision::FailedEarlier
        );
        // A deliberate retry by the model is a fresh call and runs.
        assert!(matches!(
            resumed.begin("shell", &args("boom")).unwrap(),
            LedgerDecision::Execute(_)
        ));
    }

    #[tokio::test]
    async fn a_nested_run_with_no_ledger_does_not_see_its_parents() {
        let dir = TempDir::new().unwrap();
        let parent = Arc::new(ProgressLedger::open(&dir.path().join("p.ledger"), "p").unwrap());
        ProgressLedger::scope(Some(Arc::clone(&parent)), async {
            assert!(ProgressLedger::current().is_some());
            ProgressLedger::scope(None, async {
                assert!(ProgressLedger::current().is_none());
            })
            .await;
            assert!(ProgressLedger::current().is_some());
        })
        .await;
    }

    #[test]
    fn a_ledger_for_a_different_prompt_is_refused() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        ProgressLedger::open(&path, "first prompt").unwrap();
        let error = ProgressLedger::open(&path, "another prompt").unwrap_err();
        assert!(error.to_string().contains("different prompt"));
    }

    #[test]
    fn a_torn_last_line_is_ignored_and_a_finished_run_leaves_no_ledger() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        {
            let first = ProgressLedger::open(&path, "prompt").unwrap();
            let LedgerDecision::Execute(done) = first.begin("shell", &args("one")).unwrap() else {
                panic!()
            };
            first.complete(&done, "out", true).unwrap();
        }
        let mut text = std::fs::read_to_string(&path).unwrap();
        text.push_str("{\"tool\":\"shell\",\"args_sha"); // killed mid-write
        std::fs::write(&path, text).unwrap();

        let resumed = ProgressLedger::open(&path, "prompt").unwrap();
        assert_eq!(
            resumed.begin("shell", &args("one")).unwrap(),
            LedgerDecision::AlreadyExecuted
        );
        resumed.finish();
        assert!(!path.exists());
    }
}
