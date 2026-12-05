//! Host seam for the service-management functions.
//!
//! The service functions pick an OS branch and spawn platform tools
//! (`launchctl`, `systemctl`, `schtasks`, ...). Routing both decisions through
//! [`ServiceHost`] lets every OS branch compile and run on any machine, and
//! lets tests inject a recording [`CommandRunner`] so no real service manager
//! or home directory is ever touched.

use anyhow::{Context, Result};
use std::ffi::{OsStr, OsString};
use std::io;
use std::path::PathBuf;
use std::process::Command;

/// The operating systems whose service manager `zeroclaw service` drives.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum HostOs {
    Macos,
    Linux,
    Windows,
}

impl HostOs {
    /// The OS this binary was built for, or `None` where no service manager is supported.
    pub(crate) fn current() -> Option<Self> {
        if cfg!(target_os = "macos") {
            Some(Self::Macos)
        } else if cfg!(target_os = "linux") {
            Some(Self::Linux)
        } else if cfg!(target_os = "windows") {
            Some(Self::Windows)
        } else {
            None
        }
    }
}

/// Captured result of a finished command (platform-neutral so fakes can build it).
#[derive(Debug, Clone, Default)]
pub(crate) struct CommandOutput {
    pub success: bool,
    pub code: Option<i32>,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

impl CommandOutput {
    /// Stdout, or stderr when stdout is blank (the same rule `run_capture` applies).
    pub(crate) fn text(&self) -> String {
        let stdout = String::from_utf8_lossy(&self.stdout);
        if stdout.trim().is_empty() {
            String::from_utf8_lossy(&self.stderr).into_owned()
        } else {
            stdout.into_owned()
        }
    }
}

/// Exit state of a command whose stdio was inherited.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct CommandStatus {
    pub success: bool,
    pub code: Option<i32>,
}

/// Process-spawning seam. `output` captures stdio; `status` inherits it.
pub(crate) trait CommandRunner {
    fn output(&self, program: &str, args: &[OsString]) -> io::Result<CommandOutput>;
    fn status(&self, program: &str, args: &[OsString]) -> io::Result<CommandStatus>;
}

/// Spawns real processes through `std::process::Command`.
pub(crate) struct SystemRunner;

impl CommandRunner for SystemRunner {
    fn output(&self, program: &str, args: &[OsString]) -> io::Result<CommandOutput> {
        let output = Command::new(program).args(args).output()?;
        Ok(CommandOutput {
            success: output.status.success(),
            code: output.status.code(),
            stdout: output.stdout,
            stderr: output.stderr,
        })
    }

    fn status(&self, program: &str, args: &[OsString]) -> io::Result<CommandStatus> {
        let status = Command::new(program).args(args).status()?;
        Ok(CommandStatus {
            success: status.success(),
            code: status.code(),
        })
    }
}

/// Everything the service functions need from the machine they manage.
pub(crate) struct ServiceHost {
    pub os: HostOs,
    pub runner: Box<dyn CommandRunner>,
    /// Path of the running executable, when it can be resolved.
    pub exe: Option<PathBuf>,
    /// The user's home directory, when it can be resolved.
    pub home: Option<PathBuf>,
    /// Real user id (Unix only); loginctl is addressed by numeric uid.
    pub uid: Option<u32>,
}

impl ServiceHost {
    /// The real machine, or `None` on an OS without a supported service manager.
    pub(crate) fn real() -> Option<Self> {
        HostOs::current().map(|os| Self {
            os,
            runner: Box::new(SystemRunner),
            exe: std::env::current_exe().ok(),
            home: directories::UserDirs::new().map(|u| u.home_dir().to_path_buf()),
            uid: real_uid(),
        })
    }

    pub(crate) fn home_dir(&self) -> Result<PathBuf> {
        self.home.clone().context("Could not find home directory")
    }

    pub(crate) fn exe_path(&self) -> Result<PathBuf> {
        self.exe
            .clone()
            .context("Failed to resolve current executable")
    }

    pub(crate) fn run_status<S: AsRef<OsStr>>(
        &self,
        program: &str,
        args: impl IntoIterator<Item = S>,
    ) -> io::Result<CommandStatus> {
        self.runner.status(program, &collect_args(args))
    }

    /// Runs a read-only probe and returns the raw outcome, so a caller can tell a missing
    /// unit from a failed query.
    pub(crate) fn run_probe<S: AsRef<OsStr>>(
        &self,
        program: &str,
        args: impl IntoIterator<Item = S>,
    ) -> io::Result<CommandOutput> {
        self.runner.output(program, &collect_args(args))
    }

    /// Runs a command, failing with its trimmed stderr on a non-zero exit.
    pub(crate) fn run_checked<S: AsRef<OsStr>>(
        &self,
        program: &str,
        args: impl IntoIterator<Item = S>,
    ) -> Result<()> {
        let output = self
            .runner
            .output(program, &collect_args(args))
            .context("Failed to spawn command")?;
        if !output.success {
            let stderr = String::from_utf8_lossy(&output.stderr);
            anyhow::bail!("Command failed: {}", stderr.trim());
        }
        Ok(())
    }

    /// Runs a command and returns stdout, falling back to stderr when stdout is blank.
    pub(crate) fn run_capture<S: AsRef<OsStr>>(
        &self,
        program: &str,
        args: impl IntoIterator<Item = S>,
    ) -> Result<String> {
        let output = self
            .runner
            .output(program, &collect_args(args))
            .context("Failed to spawn command")?;
        let mut text = String::from_utf8_lossy(&output.stdout).to_string();
        if text.trim().is_empty() {
            text = String::from_utf8_lossy(&output.stderr).to_string();
        }
        Ok(text)
    }
}

fn collect_args<S: AsRef<OsStr>>(args: impl IntoIterator<Item = S>) -> Vec<OsString> {
    args.into_iter()
        .map(|arg| arg.as_ref().to_os_string())
        .collect()
}

#[cfg(unix)]
pub(crate) fn real_uid() -> Option<u32> {
    // SAFETY: getuid() has no preconditions and returns the real UID of the
    // process. loginctl accepts the numeric UID, which avoids trusting $USER.
    Some(unsafe { libc::getuid() })
}

#[cfg(not(unix))]
pub(crate) fn real_uid() -> Option<u32> {
    None
}
