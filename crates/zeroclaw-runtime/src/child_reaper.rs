//! Cleanup that survives the agent's own death.
//!
//! `Drop` never runs when the agent is killed with SIGKILL or ends on the
//! default SIGTERM, so a shell child that started its own session (the shell
//! tool does) would keep running with nobody to stop it, and a background task
//! record would stay `running` for an owner that no longer exists.
//!
//! The agent therefore starts one small watchdog: this same binary re-run as
//! `__child-reaper <pid>`, in a session of its own, with a pipe from the agent
//! as its stdin. The agent writes what needs cleaning up. When the pipe closes
//! (the agent exited for any reason, however abruptly) the watchdog kills every
//! registered process group and marks the agent's task records lost. macOS has
//! no parent-death signal, so a pipe that closes with the process is the portable
//! way to notice.

#[cfg(unix)]
use std::collections::HashSet;
use std::path::Path;

/// First argument of the re-run that acts as the watchdog.
pub const WATCHDOG_ARG: &str = "__child-reaper";

#[cfg(all(unix, not(test)))]
mod link {
    use std::collections::BTreeSet;
    use std::io::Write;
    use std::process::{ChildStdin, Command, Stdio};
    use std::sync::Mutex;

    /// What the agent has asked the watchdog to watch. Kept here, not only in
    /// the watchdog, so a watchdog that dies can be replaced with nothing lost.
    #[derive(Default)]
    struct State {
        stdin: Option<ChildStdin>,
        groups: BTreeSet<i32>,
        task_dbs: BTreeSet<String>,
        spawn_failures: u32,
    }

    static STATE: Mutex<State> = Mutex::new(State {
        stdin: None,
        groups: BTreeSet::new(),
        task_dbs: BTreeSet::new(),
        spawn_failures: 0,
    });

    fn spawn_watchdog() -> Option<ChildStdin> {
        use std::os::unix::process::CommandExt;

        let exe = std::env::current_exe().ok()?;
        let mut command = Command::new(exe);
        command
            .arg(super::WATCHDOG_ARG)
            .arg(std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        // SAFETY: setsid is async-signal-safe and the hook allocates nothing.
        // A session of its own means a signal sent to the agent's process group
        // does not reach the watchdog, which must outlive the agent.
        unsafe {
            command.pre_exec(|| {
                if libc::setsid() == -1 {
                    Err(std::io::Error::last_os_error())
                } else {
                    Ok(())
                }
            });
        }
        let mut child = command.spawn().ok()?;
        let stdin = child.stdin.take();
        // Reap it when it exits, so a watchdog that dies while the agent lives
        // does not linger as a zombie.
        std::thread::spawn(move || {
            let _ = child.wait();
        });
        stdin
    }

    fn write_line(stdin: &mut ChildStdin, line: &str) -> bool {
        writeln!(stdin, "{line}")
            .and_then(|()| stdin.flush())
            .is_ok()
    }

    /// Bring the watchdog up to date with everything registered so far.
    fn replay(state: &mut State) -> bool {
        let Some(mut stdin) = state.stdin.take() else {
            return false;
        };
        let mut ok = true;
        for task_db in &state.task_dbs {
            ok = ok && write_line(&mut stdin, &format!("T{task_db}"));
        }
        for pgid in &state.groups {
            ok = ok && write_line(&mut stdin, &format!("+{pgid}"));
        }
        if ok {
            state.stdin = Some(stdin);
        }
        ok
    }

    fn ensure_running(state: &mut State) {
        const MAX_SPAWN_FAILURES: u32 = 3;
        if state.stdin.is_some() || state.spawn_failures >= MAX_SPAWN_FAILURES {
            return;
        }
        state.stdin = spawn_watchdog();
        if state.stdin.is_none() {
            state.spawn_failures += 1;
            ::zeroclaw_log::record!(
                WARN,
                ::zeroclaw_log::Event::new(module_path!(), ::zeroclaw_log::Action::Note)
                    .with_outcome(::zeroclaw_log::EventOutcome::Failure),
                "child-reaper watchdog could not be started; children will not be reaped if the agent is killed"
            );
        } else if !replay(state) {
            state.spawn_failures += 1;
        }
    }

    fn send(state: &mut State, line: &str) {
        ensure_running(state);
        if let Some(stdin) = state.stdin.as_mut()
            && !write_line(stdin, line)
        {
            // The watchdog is gone: start a new one and give it everything.
            state.stdin = None;
            ensure_running(state);
        }
    }

    pub(super) fn group(pgid: i32, add: bool) {
        let mut state = STATE.lock().unwrap_or_else(|p| p.into_inner());
        if add {
            state.groups.insert(pgid);
            send(&mut state, &format!("+{pgid}"));
        } else {
            state.groups.remove(&pgid);
            if state.stdin.is_some() {
                send(&mut state, &format!("-{pgid}"));
            }
        }
    }

    pub(super) fn task_db(line: String) {
        let mut state = STATE.lock().unwrap_or_else(|p| p.into_inner());
        state.task_dbs.insert(line.clone());
        send(&mut state, &format!("T{line}"));
    }
}

#[cfg(not(all(unix, not(test))))]
mod link {
    pub(super) fn group(_pgid: i32, _add: bool) {}
    pub(super) fn task_db(_line: String) {}
}

/// Ask the watchdog to kill this process group if the agent dies.
pub fn register_group(pgid: i32) {
    if pgid > 1 {
        link::group(pgid, true);
    }
}

/// The group ended normally; the watchdog must not signal a recycled id.
pub fn unregister_group(pgid: i32) {
    if pgid > 1 {
        link::group(pgid, false);
    }
}

/// Ask the watchdog to mark this agent's `running` task rows lost if it dies.
/// `boot_id` is the owner identity those rows were written with: rows of any
/// other owner are never touched.
pub fn register_task_db(path: &Path, boot_id: &str) {
    let path = path.display().to_string();
    if path.contains(['\n', '\t']) || boot_id.contains(['\n', '\t']) {
        return;
    }
    link::task_db(format!("{boot_id}\t{path}"));
}

/// How often the watchdog forgets groups that have no members left.
#[cfg(unix)]
const PRUNE_EVERY: std::time::Duration = std::time::Duration::from_secs(2);

#[cfg(unix)]
fn group_has_no_members(pgid: i32) -> bool {
    // SAFETY: signal 0 only checks that the group exists; no pointers are passed.
    let result = unsafe { libc::kill(-pgid, 0) };
    result == -1 && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
}

/// The watchdog process. Never returns.
///
/// It only acts for the process that started it: a manual run, or a run whose
/// parent is not `parent_pid`, exits at once without reading anything.
#[cfg(unix)]
pub fn run_watchdog(parent_pid: i64) -> ! {
    use std::io::BufRead;

    // SAFETY: getppid has no preconditions and takes no pointers.
    let actual_parent = i64::from(unsafe { libc::getppid() });
    if parent_pid <= 1 || actual_parent != parent_pid {
        std::process::exit(0);
    }
    let mut groups: HashSet<i32> = HashSet::new();
    let mut task_dbs: Vec<(String, std::path::PathBuf)> = Vec::new();

    // Lines arrive on a thread so this loop can also wake on a timer.
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines() {
            let Ok(line) = line else { break };
            if tx.send(line).is_err() {
                break;
            }
        }
        // Dropping the sender is how the loop learns the pipe closed.
    });
    let mut last_prune = std::time::Instant::now();
    loop {
        // A deadline, not only an idle timeout: a steady stream of lines must
        // not be able to postpone pruning.
        let wait = PRUNE_EVERY.saturating_sub(last_prune.elapsed());
        let received = rx.recv_timeout(wait);
        if last_prune.elapsed() >= PRUNE_EVERY {
            // A group with no members left may have its id reused by an
            // unrelated process; forget it before that can matter.
            groups.retain(|pgid| !group_has_no_members(*pgid));
            last_prune = std::time::Instant::now();
        }
        match received {
            Ok(line) => {
                let (kind, rest) = line.split_at(line.chars().next().map_or(0, char::len_utf8));
                match kind {
                    "+" => {
                        if let Ok(pgid) = rest.parse::<i32>()
                            && pgid > 1
                        {
                            groups.insert(pgid);
                        }
                    }
                    "-" => {
                        if let Ok(pgid) = rest.parse::<i32>() {
                            groups.remove(&pgid);
                        }
                    }
                    "T" => {
                        if let Some((boot_id, path)) = rest.split_once('\t') {
                            task_dbs.push((boot_id.to_string(), std::path::PathBuf::from(path)));
                        }
                    }
                    _ => {}
                }
            }
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    // The pipe closed: the agent is gone.
    for pgid in groups {
        if let Some(group) = pgid.checked_neg().filter(|_| pgid > 1) {
            // SAFETY: a negative pid addresses the registered group only; no
            // pointers are passed.
            unsafe {
                libc::kill(group, libc::SIGKILL);
            }
        }
    }
    for (boot_id, path) in task_dbs {
        let _ = mark_tasks_lost(&path, parent_pid, &boot_id);
    }
    std::process::exit(0)
}

#[cfg(not(unix))]
pub fn run_watchdog(_parent_pid: i64) -> ! {
    std::process::exit(0)
}

/// Mark every task still `running` for this owner as lost, the transition the
/// recovery pass makes for a dead owner. A row whose terminal settlement is
/// already in progress is left to the recovery pass, which promotes it.
pub fn mark_tasks_lost(db: &Path, owner_pid: i64, owner_boot_id: &str) -> rusqlite::Result<usize> {
    let conn = rusqlite::Connection::open(db)?;
    conn.busy_timeout(std::time::Duration::from_secs(5))?;
    conn.execute(
        "UPDATE tasks
            SET status = 'lost',
                error = COALESCE(error, 'task owner is no longer available'),
                finished_at = ?1
          WHERE status = 'running'
            AND owner_pid = ?2
            AND owner_boot_id = ?3
            AND NOT EXISTS (
                SELECT 1 FROM terminal_settlement_intents i WHERE i.task_id = tasks.id
            )",
        rusqlite::params![chrono::Utc::now().to_rfc3339(), owner_pid, owner_boot_id],
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_dead_owners_running_rows_become_lost_and_others_are_left_alone() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("control_plane.db");
        let conn = rusqlite::Connection::open(&path).unwrap();
        conn.execute_batch(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL,
                owner_pid INTEGER NOT NULL, owner_boot_id TEXT NOT NULL DEFAULT '',
                error TEXT, finished_at TEXT);
             CREATE TABLE terminal_settlement_intents (task_id TEXT PRIMARY KEY);
             INSERT INTO tasks (id, status, owner_pid, owner_boot_id) VALUES
                ('mine', 'running', 4242, 'boot-a'),
                ('other', 'running', 7, 'boot-a'),
                ('reused_pid', 'running', 4242, 'boot-b'),
                ('settling', 'running', 4242, 'boot-a'),
                ('done', 'completed', 4242, 'boot-a');
             INSERT INTO terminal_settlement_intents (task_id) VALUES ('settling');",
        )
        .unwrap();
        drop(conn);

        assert_eq!(mark_tasks_lost(&path, 4242, "boot-a").unwrap(), 1);

        let conn = rusqlite::Connection::open(&path).unwrap();
        let status = |id: &str| -> String {
            conn.query_row("SELECT status FROM tasks WHERE id = ?1", [id], |r| r.get(0))
                .unwrap()
        };
        assert_eq!(status("mine"), "lost");
        assert_eq!(status("other"), "running");
        assert_eq!(
            status("reused_pid"),
            "running",
            "another boot's row is not ours"
        );
        assert_eq!(
            status("settling"),
            "running",
            "left to the settlement recovery"
        );
        assert_eq!(status("done"), "completed");
    }

    #[cfg(unix)]
    #[test]
    fn the_watchdog_kills_a_registered_group_when_its_pipe_closes() {
        use std::io::Write;
        use std::os::unix::process::CommandExt;
        use std::process::{Command, Stdio};

        // A stand-in for the agent's shell child: its own session, long sleep.
        let mut victim = Command::new("sleep");
        victim.arg("29999");
        // SAFETY: setsid is async-signal-safe.
        unsafe {
            victim.pre_exec(|| {
                if libc::setsid() == -1 {
                    Err(std::io::Error::last_os_error())
                } else {
                    Ok(())
                }
            });
        }
        let mut victim = victim.spawn().unwrap();
        let pgid = i32::try_from(victim.id()).unwrap();

        // The watchdog is this test binary re-run on a test that acts as it.
        let mut watchdog = Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "child_reaper::tests::watchdog_entry",
                "--nocapture",
            ])
            .env("ZEROCLAW_TEST_WATCHDOG", std::process::id().to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let mut pipe = watchdog.stdin.take().unwrap();
        writeln!(pipe, "+{pgid}").unwrap();
        pipe.flush().unwrap();
        std::thread::sleep(std::time::Duration::from_millis(300));
        assert!(
            victim.try_wait().unwrap().is_none(),
            "still alive while the pipe is open"
        );

        drop(pipe); // the agent "dies"
        let status = {
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
            loop {
                if let Some(status) = victim.try_wait().unwrap() {
                    break Some(status);
                }
                if std::time::Instant::now() > deadline {
                    break None;
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
        };
        let _ = watchdog.wait();
        if status.is_none() {
            let _ = victim.kill();
        }
        assert!(
            status.is_some(),
            "the watchdog must kill the registered group"
        );
    }

    /// Only meaningful when re-run by the test above.
    #[cfg(unix)]
    #[test]
    fn watchdog_entry() {
        if let Some(parent) = std::env::var("ZEROCLAW_TEST_WATCHDOG")
            .ok()
            .and_then(|v| v.parse::<i64>().ok())
        {
            run_watchdog(parent);
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_watchdog_run_by_anyone_but_its_parent_exits_without_acting() {
        use std::process::{Command, Stdio};

        // Claims a parent that is not the process that started it.
        let status = Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "child_reaper::tests::watchdog_entry",
                "--nocapture",
            ])
            .env("ZEROCLAW_TEST_WATCHDOG", "2")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .unwrap();
        assert!(status.success());
    }
}
