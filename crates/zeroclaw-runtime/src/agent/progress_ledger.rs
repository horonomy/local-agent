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
use std::time::{Duration, Instant};

use anyhow::{Result, bail};
use sha2::{Digest, Sha256};
use tokio::task_local;

use crate::security::policy_contract::args_sha256;

const LEDGER_VERSION: u32 = 1;

/// Another process (or task) holds this run's ledger. A run has one owner at a
/// time, so a second resumer must not execute anything: it would repeat tool
/// calls the owner is making.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RunInProgress;

impl std::fmt::Display for RunInProgress {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("another run holds this progress ledger")
    }
}

impl std::error::Error for RunInProgress {}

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
    /// Execution-tree iterations this run has paid for, across every process
    /// that has worked on it. Never decreases.
    spent: usize,
    /// The tree cap recorded when the run first had one, so a resume cannot
    /// raise it by changing configuration.
    tree_limit: Option<usize>,
    /// A write failed part way. The file may now end in a partial record, so
    /// nothing more is appended: a later record would be glued onto it.
    poisoned: bool,
}

impl Inner {
    /// Append one record and fsync it. A failure poisons the ledger.
    fn append(&mut self, record: &str) -> Result<()> {
        if self.poisoned {
            bail!("progress ledger is unusable after a failed write");
        }
        let written = writeln!(self.file, "{record}").and_then(|()| self.file.sync_data());
        if let Err(error) = written {
            self.poisoned = true;
            return Err(error.into());
        }
        Ok(())
    }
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
        let (mut file, existing) = open_locked(path)?;
        let mut past: HashMap<(String, String), VecDeque<PastState>> = HashMap::new();
        let mut needs_header = true;
        let mut spent = 0usize;
        let mut tree_limit: Option<usize> = None;
        // A run killed mid-write leaves a last line with no newline. Whatever
        // the next record is, it must start on its own line or it is lost too.
        let torn = !existing.is_empty() && !existing.ends_with('\n');
        for line in existing.lines() {
            let Ok(record) = serde_json::from_str::<serde_json::Value>(line) else {
                // A torn line is not a record. A torn spend still counts: the
                // iteration it was paying for may have started, and a spend
                // must never be refunded by a crash.
                if is_torn_spend(line) {
                    spent += 1;
                }
                continue;
            };
            if record.get("header").and_then(serde_json::Value::as_bool) == Some(true) {
                needs_header = false;
                if record.get("version").and_then(serde_json::Value::as_u64)
                    != Some(u64::from(LEDGER_VERSION))
                {
                    bail!("progress ledger has an unsupported version; refusing to reuse it");
                }
                if record
                    .get("prompt_sha256")
                    .and_then(serde_json::Value::as_str)
                    != Some(prompt_sha256.as_str())
                {
                    bail!("progress ledger belongs to a different prompt; refusing to reuse it");
                }
                continue;
            }
            if record.get("spend").is_some() {
                spent += 1;
                continue;
            }
            if let Some(limit) = record.get("tree_limit").and_then(serde_json::Value::as_u64) {
                tree_limit.get_or_insert(usize::try_from(limit).unwrap_or(usize::MAX));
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

        if torn {
            writeln!(file)?;
            file.sync_data()?;
        }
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
            inner: Mutex::new(Inner {
                file,
                past,
                spent,
                tree_limit,
                poisoned: false,
            }),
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
        inner.append(&record.to_string())?;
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
        inner.append(&record.to_string())?;
        Ok(())
    }

    /// Iterations of the execution-tree budget this run has paid for so far.
    #[must_use]
    pub fn spent(&self) -> usize {
        self.inner.lock().unwrap_or_else(|p| p.into_inner()).spent
    }

    /// Durably record that one tree iteration is being paid for. Returns only
    /// after the record is on disk, so a crash after this call can never refund
    /// the iteration.
    pub fn record_spend(&self) -> Result<()> {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        inner.append("{\"spend\":1}")?;
        inner.spent += 1;
        Ok(())
    }

    /// Remember the tree cap this run started with and return the cap that
    /// applies: the smaller of the recorded one and `configured`, so raising the
    /// limit in configuration cannot buy a resumed run more iterations.
    pub fn bind_tree_limit(&self, configured: usize) -> Result<usize> {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(recorded) = inner.tree_limit {
            return Ok(recorded.min(configured));
        }
        inner.append(&format!("{{\"tree_limit\":{configured}}}"))?;
        inner.tree_limit = Some(configured);
        Ok(configured)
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

/// A line that is not a record but is the beginning of a spend record, however
/// short: the write was cut off, and the iteration it paid for may have begun.
/// At least `{"s` is required so a torn tool record (`{"t...`) or header
/// (`{"h...`) is never mistaken for one.
fn is_torn_spend(line: &str) -> bool {
    const SPEND: &str = "{\"spend\":1}";
    line.len() >= 3 && SPEND.starts_with(line)
}

/// How long a held ledger lock is waited on before the run is reported as in
/// progress. A lock can look held for a moment after its owner dropped the file:
/// a process spawned while the ledger was open carries a copy of the descriptor
/// until it execs, and the kernel keeps the lock while any copy lives. A real
/// concurrent run holds the lock for its whole life, so this only delays its
/// refusal.
const LOCK_GRACE: Duration = Duration::from_millis(500);
const LOCK_POLL: Duration = Duration::from_millis(10);

fn lock_exclusive(file: &std::fs::File) -> Result<()> {
    let deadline = Instant::now() + LOCK_GRACE;
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(()),
            Err(std::fs::TryLockError::WouldBlock) if Instant::now() < deadline => {
                std::thread::sleep(LOCK_POLL);
            }
            Err(std::fs::TryLockError::WouldBlock) => return Err(RunInProgress.into()),
            Err(std::fs::TryLockError::Error(error)) => return Err(error.into()),
        }
    }
}

/// Open `path` and take its exclusive lock, returning the file and its text.
///
/// `finish` unlinks a ledger while its owner still holds the lock, so a waiter
/// can win the lock on a file that no longer has a name. The path's identity is
/// checked after locking; a replaced or removed file is reopened, never used.
fn open_locked(path: &Path) -> Result<(std::fs::File, String)> {
    use std::io::Read;
    for _ in 0..3 {
        let mut options = std::fs::OpenOptions::new();
        options.read(true).append(true).create(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(path)?;
        lock_exclusive(&file)?;
        if !same_file(&file, path) {
            continue;
        }
        let mut text = String::new();
        // Lossy: a torn multi-byte tail must not make the whole ledger unreadable.
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        text.push_str(&String::from_utf8_lossy(&bytes));
        return Ok((file, text));
    }
    bail!("progress ledger path kept changing while it was being opened")
}

#[cfg(unix)]
fn same_file(file: &std::fs::File, path: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    match (file.metadata(), std::fs::metadata(path)) {
        (Ok(open), Ok(named)) => open.dev() == named.dev() && open.ino() == named.ino(),
        _ => false,
    }
}

#[cfg(not(unix))]
fn same_file(_file: &std::fs::File, path: &Path) -> bool {
    path.exists()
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

    #[test]
    fn a_second_opener_of_a_held_ledger_is_refused_without_touching_it() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let owner = ProgressLedger::open(&path, "prompt").unwrap();
        let LedgerDecision::Execute(call) = owner.begin("shell", &args("one")).unwrap() else {
            panic!()
        };
        let before = std::fs::read(&path).unwrap();

        let error = ProgressLedger::open(&path, "prompt").unwrap_err();
        assert!(error.downcast_ref::<RunInProgress>().is_some());
        assert_eq!(std::fs::read(&path).unwrap(), before);

        owner.complete(&call, "out", true).unwrap();
        drop(owner);
        // Once the owner is gone the run can be resumed.
        let resumed = ProgressLedger::open(&path, "prompt").unwrap();
        assert_eq!(
            resumed.begin("shell", &args("one")).unwrap(),
            LedgerDecision::AlreadyExecuted
        );
    }

    #[test]
    fn a_lock_released_just_after_the_attempt_is_still_acquired() {
        // A lock that a spawned child briefly keeps alive is released within
        // moments; the opener must wait for it rather than report a second run.
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let owner = ProgressLedger::open(&path, "prompt").unwrap();
        let release = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(60));
            drop(owner);
        });
        let resumed = ProgressLedger::open(&path, "prompt");
        release.join().unwrap();
        assert!(resumed.is_ok(), "{:?}", resumed.err());
    }

    #[test]
    fn a_ledger_removed_by_its_owner_is_never_used_by_a_waiter() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        let owner = ProgressLedger::open(&path, "prompt").unwrap();
        // The owner finishes: the name is gone but the lock is still held.
        let stale = std::fs::OpenOptions::new()
            .read(true)
            .append(true)
            .open(&path)
            .unwrap();
        owner.finish();
        assert!(!same_file(&stale, &path));
        drop(owner);

        let fresh = ProgressLedger::open(&path, "prompt").unwrap();
        assert!(path.exists());
        assert!(matches!(
            fresh.begin("shell", &args("one")).unwrap(),
            LedgerDecision::Execute(_)
        ));
    }

    #[test]
    fn a_record_appended_after_a_torn_line_stays_readable() {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("run.ledger");
        drop(ProgressLedger::open(&path, "prompt").unwrap());
        let mut text = std::fs::read_to_string(&path).unwrap();
        text.push_str("{\"tool\":\"shell\",\"args_sha"); // killed mid-write, no newline
        std::fs::write(&path, text).unwrap();

        let resumed = ProgressLedger::open(&path, "prompt").unwrap();
        let LedgerDecision::Execute(call) = resumed.begin("shell", &args("two")).unwrap() else {
            panic!()
        };
        resumed.complete(&call, "out", true).unwrap();
        drop(resumed);

        let again = ProgressLedger::open(&path, "prompt").unwrap();
        assert_eq!(
            again.begin("shell", &args("two")).unwrap(),
            LedgerDecision::AlreadyExecuted
        );
    }

    #[test]
    fn a_ledger_with_another_version_or_no_version_is_refused() {
        let dir = TempDir::new().unwrap();
        let sha = hex::encode(Sha256::digest(b"prompt"));
        for header in [
            format!("{{\"header\":true,\"version\":99,\"prompt_sha256\":\"{sha}\"}}"),
            format!("{{\"header\":true,\"prompt_sha256\":\"{sha}\"}}"),
        ] {
            let path = dir.path().join("run.ledger");
            std::fs::write(&path, format!("{header}\n")).unwrap();
            let error = ProgressLedger::open(&path, "prompt").unwrap_err();
            assert!(error.to_string().contains("unsupported version"), "{error}");
            std::fs::remove_file(&path).unwrap();
        }
    }

    #[test]
    fn a_spend_cut_off_at_any_point_still_counts_exactly_once() {
        for tail in [
            "{\"s",
            "{\"sp",
            "{\"spend",
            "{\"spend\":",
            "{\"spend\":1",
            "{\"spend\":1}",
        ] {
            let dir = TempDir::new().unwrap();
            let path = dir.path().join("run.ledger");
            {
                let ledger = ProgressLedger::open(&path, "prompt").unwrap();
                ledger.record_spend().unwrap();
            }
            let mut text = std::fs::read_to_string(&path).unwrap();
            text.push_str(tail); // killed mid-record: no newline
            std::fs::write(&path, text).unwrap();
            let resumed = ProgressLedger::open(&path, "prompt").unwrap();
            assert_eq!(resumed.spent(), 2, "tail {tail:?}");
            // And it keeps counting the same way on the next resume.
            drop(resumed);
            let again = ProgressLedger::open(&path, "prompt").unwrap();
            assert_eq!(again.spent(), 2, "second resume, tail {tail:?}");
        }
    }

    #[test]
    fn a_torn_tool_or_header_record_is_not_a_spend() {
        for tail in [
            "{",
            "{\"",
            "{\"t",
            "{\"tool\":\"sh",
            "{\"h",
            "{\"header\":tr",
        ] {
            let dir = TempDir::new().unwrap();
            let path = dir.path().join("run.ledger");
            drop(ProgressLedger::open(&path, "prompt").unwrap());
            let mut text = std::fs::read_to_string(&path).unwrap();
            text.push_str(tail);
            std::fs::write(&path, text).unwrap();
            assert_eq!(
                ProgressLedger::open(&path, "prompt").unwrap().spent(),
                0,
                "{tail:?}"
            );
        }
    }
}
