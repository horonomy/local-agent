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
    use std::io::Write;
    use std::process::{ChildStdin, Command, Stdio};
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicBool, Ordering};

    static LINK: Mutex<Option<ChildStdin>> = Mutex::new(None);
    static SPAWN_FAILED: AtomicBool = AtomicBool::new(false);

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
        child.stdin.take()
    }

    pub(super) fn send(line: &str) {
        if line.contains('\n') {
            return;
        }
        let mut link = LINK.lock().unwrap_or_else(|p| p.into_inner());
        if link.is_none() && !SPAWN_FAILED.load(Ordering::Relaxed) {
            *link = spawn_watchdog();
            if link.is_none() {
                SPAWN_FAILED.store(true, Ordering::Relaxed);
            }
        }
        if let Some(stdin) = link.as_mut()
            && writeln!(stdin, "{line}")
                .and_then(|()| stdin.flush())
                .is_err()
        {
            *link = None;
        }
    }
}

#[cfg(not(all(unix, not(test))))]
mod link {
    pub(super) fn send(_line: &str) {}
}

/// Ask the watchdog to kill this process group if the agent dies.
pub fn register_group(pgid: i32) {
    if pgid > 1 {
        link::send(&format!("+{pgid}"));
    }
}

/// The group ended normally; the watchdog must not signal a recycled id.
pub fn unregister_group(pgid: i32) {
    if pgid > 1 {
        link::send(&format!("-{pgid}"));
    }
}

/// Ask the watchdog to mark this agent's `running` task rows lost if it dies.
pub fn register_task_db(path: &Path) {
    link::send(&format!("T{}", path.display()));
}

/// The watchdog process. Never returns.
#[cfg(unix)]
pub fn run_watchdog(parent_pid: i64) -> ! {
    use std::io::BufRead;

    let mut groups: HashSet<i32> = HashSet::new();
    let mut task_db: Option<std::path::PathBuf> = None;
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        let (kind, rest) = line.split_at(line.chars().next().map_or(0, char::len_utf8));
        match kind {
            "+" => {
                if let Ok(pgid) = rest.parse() {
                    groups.insert(pgid);
                }
            }
            "-" => {
                if let Ok(pgid) = rest.parse::<i32>() {
                    groups.remove(&pgid);
                }
            }
            "T" => task_db = Some(std::path::PathBuf::from(rest)),
            _ => {}
        }
    }
    // The pipe closed: the agent is gone.
    for pgid in groups {
        // SAFETY: a negative pid addresses the registered group only; no
        // pointers are passed.
        unsafe {
            libc::kill(-pgid, libc::SIGKILL);
        }
    }
    if let Some(path) = task_db {
        let _ = mark_tasks_lost(&path, parent_pid);
    }
    std::process::exit(0)
}

#[cfg(not(unix))]
pub fn run_watchdog(_parent_pid: i64) -> ! {
    std::process::exit(0)
}

/// Mark every task still `running` for `owner_pid` as lost, the same
/// transition the recovery pass makes for a dead owner.
pub fn mark_tasks_lost(db: &Path, owner_pid: i64) -> rusqlite::Result<usize> {
    let conn = rusqlite::Connection::open(db)?;
    conn.busy_timeout(std::time::Duration::from_secs(5))?;
    conn.execute(
        "UPDATE tasks
            SET status = 'lost',
                error = COALESCE(error, 'task owner is no longer available'),
                finished_at = ?1
          WHERE status = 'running' AND owner_pid = ?2",
        rusqlite::params![chrono::Utc::now().to_rfc3339(), owner_pid],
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
                owner_pid INTEGER NOT NULL, error TEXT, finished_at TEXT);
             INSERT INTO tasks (id, status, owner_pid) VALUES
                ('mine', 'running', 4242),
                ('other', 'running', 7),
                ('done', 'completed', 4242);",
        )
        .unwrap();
        drop(conn);

        assert_eq!(mark_tasks_lost(&path, 4242).unwrap(), 1);

        let conn = rusqlite::Connection::open(&path).unwrap();
        let status = |id: &str| -> String {
            conn.query_row("SELECT status FROM tasks WHERE id = ?1", [id], |r| r.get(0))
                .unwrap()
        };
        assert_eq!(status("mine"), "lost");
        assert_eq!(status("other"), "running");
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
            .env("ZEROCLAW_TEST_WATCHDOG", "1")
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
        if std::env::var_os("ZEROCLAW_TEST_WATCHDOG").is_some() {
            run_watchdog(i64::from(std::process::id()));
        }
    }
}
