//! Characterization tests: pin the exact command sequence each service action
//! issues on each OS. Every test injects a recording fake runner and a temp
//! home, so no real service manager or home directory is touched. A future
//! behaviour change must show up here as a test diff.

use super::host::{CommandOutput, CommandRunner, CommandStatus, HostOs, ServiceHost};
use super::*;
use std::cell::RefCell;
use std::collections::HashMap;
use std::io;
use std::rc::Rc;

type CallLog = Rc<RefCell<Vec<String>>>;

/// Records every spawn as one line and answers from scripted responses.
struct RecordingRunner {
    calls: CallLog,
    outputs: HashMap<String, CommandOutput>,
    statuses: HashMap<String, CommandStatus>,
}

fn render_call(kind: &str, program: &str, args: &[OsString]) -> String {
    let mut line = format!("{kind}{program}");
    for arg in args {
        let arg = arg.to_string_lossy();
        if arg.contains(char::is_whitespace) {
            line.push_str(&format!(" '{arg}'"));
        } else {
            line.push(' ');
            line.push_str(&arg);
        }
    }
    line
}

impl CommandRunner for RecordingRunner {
    fn output(&self, program: &str, args: &[OsString]) -> io::Result<CommandOutput> {
        let line = render_call("", program, args);
        self.calls.borrow_mut().push(line.clone());
        Ok(self.outputs.get(&line).cloned().unwrap_or(CommandOutput {
            success: true,
            code: Some(0),
            ..CommandOutput::default()
        }))
    }

    fn status(&self, program: &str, args: &[OsString]) -> io::Result<CommandStatus> {
        let line = render_call("[status] ", program, args);
        self.calls.borrow_mut().push(line.clone());
        Ok(self.statuses.get(&line).copied().unwrap_or(CommandStatus {
            success: true,
            code: Some(0),
        }))
    }
}

struct Fixture {
    _temp: tempfile::TempDir,
    home: PathBuf,
    calls: CallLog,
    host: ServiceHost,
    config: Config,
}

fn fixture_with(
    os: HostOs,
    config_dir_name: &str,
    outputs: &[(&str, CommandOutput)],
    statuses: &[(&str, CommandStatus)],
) -> Fixture {
    let temp = tempfile::tempdir().expect("tempdir");
    let home = temp.path().join("home");
    fs::create_dir_all(&home).expect("create fake home");
    let calls: CallLog = Rc::default();
    let runner = RecordingRunner {
        calls: Rc::clone(&calls),
        outputs: outputs
            .iter()
            .map(|(line, out)| ((*line).to_string(), out.clone()))
            .collect(),
        statuses: statuses
            .iter()
            .map(|(line, status)| ((*line).to_string(), *status))
            .collect(),
    };
    let exe = match os {
        HostOs::Windows => PathBuf::from(r"C:\zc\zeroclaw.exe"),
        _ => PathBuf::from("/opt/zc/bin/zeroclaw"),
    };
    let host = ServiceHost {
        os,
        runner: Box::new(runner),
        exe: Some(exe),
        home: Some(home.clone()),
        uid: Some(1000),
    };
    let config = Config {
        config_path: home.join(config_dir_name).join("config.toml"),
        ..Config::default()
    };
    Fixture {
        _temp: temp,
        home,
        calls,
        host,
        config,
    }
}

fn fixture(os: HostOs) -> Fixture {
    fixture_with(os, ".zeroclaw", &[], &[])
}

impl Fixture {
    fn calls(&self) -> Vec<String> {
        self.calls.borrow().clone()
    }

    fn plist(&self) -> PathBuf {
        self.home
            .join("Library")
            .join("LaunchAgents")
            .join("com.zeroclaw.daemon.plist")
    }

    fn unit(&self) -> PathBuf {
        self.home
            .join(".config")
            .join("systemd")
            .join("user")
            .join("zeroclaw.service")
    }

    fn config_dir(&self) -> PathBuf {
        self.config.config_path.parent().unwrap().to_path_buf()
    }
}

fn stdout(text: &str) -> CommandOutput {
    CommandOutput {
        success: true,
        code: Some(0),
        stdout: text.as_bytes().to_vec(),
        stderr: Vec::new(),
    }
}

fn failing(stderr: &str) -> CommandOutput {
    CommandOutput {
        success: false,
        code: Some(1),
        stdout: Vec::new(),
        stderr: stderr.as_bytes().to_vec(),
    }
}

const LINGER_PROBE: &str = "loginctl show-user 1000 --property=Linger";

// ---------------------------------------------------------------- macOS

#[test]
fn macos_install_writes_plist_to_injected_home_and_spawns_nothing() {
    let f = fixture(HostOs::Macos);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert!(f.calls().is_empty(), "{:?}", f.calls());
    let plist = fs::read_to_string(f.plist()).unwrap();
    assert!(plist.contains("<string>com.zeroclaw.daemon</string>"));
    assert!(plist.contains("/opt/zc/bin/zeroclaw"));
    assert!(f.config_dir().join("logs").is_dir());
}

#[test]
fn macos_start_loads_then_starts_the_label() {
    let f = fixture(HostOs::Macos);
    start_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            format!("launchctl load -w {}", f.plist().display()),
            "launchctl start com.zeroclaw.daemon".to_string(),
        ]
    );
}

#[test]
fn macos_stop_stops_then_unloads_and_ignores_failures() {
    let f = fixture_with(
        HostOs::Macos,
        ".zeroclaw",
        &[("launchctl stop com.zeroclaw.daemon", failing("not loaded"))],
        &[],
    );
    stop_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            "launchctl stop com.zeroclaw.daemon".to_string(),
            format!("launchctl unload -w {}", f.plist().display()),
        ]
    );
}

#[test]
fn macos_restart_is_stop_then_start() {
    let f = fixture(HostOs::Macos);
    restart_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    let plist = f.plist().display().to_string();
    assert_eq!(
        f.calls(),
        vec![
            "launchctl stop com.zeroclaw.daemon".to_string(),
            format!("launchctl unload -w {plist}"),
            format!("launchctl load -w {plist}"),
            "launchctl start com.zeroclaw.daemon".to_string(),
        ]
    );
}

#[test]
fn macos_status_and_is_running_query_launchctl_list() {
    let loaded = fixture_with(
        HostOs::Macos,
        ".zeroclaw",
        &[("launchctl list", stdout("123\t0\tcom.zeroclaw.daemon\n"))],
        &[],
    );
    status_with(&loaded.host, &loaded.config, InitSystem::Auto).unwrap();
    assert!(is_running_with(&loaded.host, &loaded.config));
    assert_eq!(loaded.calls(), vec!["launchctl list"; 2]);

    let absent = fixture(HostOs::Macos);
    assert!(!is_running_with(&absent.host, &absent.config));
    assert_eq!(absent.calls(), vec!["launchctl list"]);
}

#[test]
fn macos_uninstall_stops_then_removes_the_plist() {
    let f = fixture(HostOs::Macos);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    assert!(f.plist().exists());

    uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert!(!f.plist().exists());
    assert_eq!(
        f.calls(),
        vec![
            "launchctl stop com.zeroclaw.daemon".to_string(),
            format!("launchctl unload -w {}", f.plist().display()),
        ]
    );
}

// ---------------------------------------------------------------- Linux systemd

#[test]
fn linux_systemd_install_writes_unit_then_reloads_enables_and_probes_linger() {
    let f = fixture(HostOs::Linux);
    install_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    let unit = fs::read_to_string(f.unit()).unwrap();
    assert!(unit.contains("ExecStart=/opt/zc/bin/zeroclaw daemon"));
    assert_eq!(
        f.calls(),
        vec![
            "systemctl --user daemon-reload".to_string(),
            "systemctl --user enable zeroclaw.service".to_string(),
            LINGER_PROBE.to_string(),
        ]
    );
}

#[test]
fn linux_systemd_start_reloads_starts_and_probes_linger() {
    let f = fixture(HostOs::Linux);
    start_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            "systemctl --user daemon-reload".to_string(),
            "systemctl --user start zeroclaw.service".to_string(),
            LINGER_PROBE.to_string(),
        ]
    );
}

#[test]
fn linux_systemd_start_failure_stops_before_the_linger_probe() {
    let f = fixture_with(
        HostOs::Linux,
        ".zeroclaw",
        &[(
            "systemctl --user start zeroclaw.service",
            failing("unit not found\n"),
        )],
        &[],
    );
    let err = start_with(&f.host, &f.config, InitSystem::Systemd).unwrap_err();

    assert_eq!(err.to_string(), "Command failed: unit not found");
    assert_eq!(f.calls().len(), 2);
}

#[test]
fn linux_systemd_stop_ignores_failure() {
    let f = fixture_with(
        HostOs::Linux,
        ".zeroclaw",
        &[("systemctl --user stop zeroclaw.service", failing("x"))],
        &[],
    );
    stop_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(f.calls(), vec!["systemctl --user stop zeroclaw.service"]);
}

#[test]
fn linux_systemd_restart_reloads_then_restarts() {
    let f = fixture(HostOs::Linux);
    restart_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            "systemctl --user daemon-reload",
            "systemctl --user restart zeroclaw.service",
        ]
    );
}

#[test]
fn linux_systemd_status_queries_is_active() {
    let f = fixture(HostOs::Linux);
    status_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec!["systemctl --user is-active zeroclaw.service"]
    );
}

#[test]
fn linux_is_running_tries_systemd_then_openrc() {
    let active = fixture_with(
        HostOs::Linux,
        ".zeroclaw",
        &[(
            "systemctl --user is-active zeroclaw.service",
            stdout("active\n"),
        )],
        &[],
    );
    assert!(is_running_with(&active.host, &active.config));
    assert_eq!(
        active.calls(),
        vec!["systemctl --user is-active zeroclaw.service"]
    );

    let openrc = fixture_with(
        HostOs::Linux,
        ".zeroclaw",
        &[
            (
                "systemctl --user is-active zeroclaw.service",
                stdout("inactive\n"),
            ),
            ("rc-service zeroclaw status", stdout(" * status: started\n")),
        ],
        &[],
    );
    assert!(is_running_with(&openrc.host, &openrc.config));
    assert_eq!(
        openrc.calls(),
        vec![
            "systemctl --user is-active zeroclaw.service",
            "rc-service zeroclaw status",
        ]
    );
}

#[test]
fn linux_systemd_uninstall_stops_removes_unit_and_reloads() {
    let f = fixture(HostOs::Linux);
    install_with(&f.host, &f.config, InitSystem::Systemd).unwrap();
    f.calls.borrow_mut().clear();

    uninstall_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert!(!f.unit().exists());
    assert_eq!(
        f.calls(),
        vec![
            "systemctl --user stop zeroclaw.service",
            "systemctl --user daemon-reload",
        ]
    );
}

#[test]
fn linux_named_instance_targets_its_own_unit_but_install_is_refused() {
    let f = fixture_with(HostOs::Linux, ".zeroclaw-p1", &[], &[]);

    stop_with(&f.host, &f.config, InitSystem::Systemd).unwrap();
    assert_eq!(f.calls(), vec!["systemctl --user stop zeroclaw-p1.service"]);

    f.calls.borrow_mut().clear();
    assert!(install_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(f.calls().is_empty());
}

#[test]
fn linux_systemd_logs_run_journalctl_with_inherited_stdio() {
    let f = fixture(HostOs::Linux);
    logs_with(&f.host, &f.config, InitSystem::Systemd, 25, true).unwrap();

    assert_eq!(
        f.calls(),
        vec!["[status] journalctl --user -u zeroclaw.service -n 25 --no-pager -f"]
    );
}

// ---------------------------------------------------------------- Linux OpenRC

#[test]
fn linux_openrc_start_stop_restart_status_use_rc_service() {
    let f = fixture(HostOs::Linux);
    start_with(&f.host, &f.config, InitSystem::Openrc).unwrap();
    stop_with(&f.host, &f.config, InitSystem::Openrc).unwrap();
    restart_with(&f.host, &f.config, InitSystem::Openrc).unwrap();
    status_with(&f.host, &f.config, InitSystem::Openrc).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            "rc-service zeroclaw start",
            "rc-service zeroclaw stop",
            "rc-service zeroclaw restart",
            "rc-service zeroclaw status",
        ]
    );
}

// ---------------------------------------------------------------- Windows

fn replaceable_probe() -> String {
    format!(
        "[status] powershell -NoProfile -NonInteractive -Command '{}'",
        windows_task_replaceable_command("ZeroClaw Daemon")
    )
}

fn state_probe() -> String {
    format!(
        "[status] powershell -NoProfile -NonInteractive -Command '{}'",
        windows_task_state_command("ZeroClaw Daemon")
    )
}

#[test]
fn windows_install_checks_replaceable_then_creates_the_task() {
    let f = fixture(HostOs::Windows);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    let action = format!(
        r#""C:\zc\zeroclaw.exe" --config-dir "{}" service run-windows-daemon"#,
        f.config_dir().display()
    );
    assert_eq!(
        f.calls(),
        vec![
            replaceable_probe(),
            format!(
                "schtasks /Create /TN 'ZeroClaw Daemon' /SC ONLOGON /TR '{action}' /RL LIMITED /F"
            ),
        ]
    );
}

#[test]
fn windows_install_refuses_when_task_is_not_replaceable() {
    let f = fixture_with(
        HostOs::Windows,
        ".zeroclaw",
        &[],
        &[(
            replaceable_probe().as_str(),
            CommandStatus {
                success: false,
                code: Some(6),
            },
        )],
    );
    assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![replaceable_probe()]);
}

#[test]
fn windows_start_stop_restart_use_schtasks() {
    let f = fixture(HostOs::Windows);
    start_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    stop_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    restart_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            "schtasks /Run /TN 'ZeroClaw Daemon'",
            "schtasks /End /TN 'ZeroClaw Daemon'",
            "schtasks /End /TN 'ZeroClaw Daemon'",
            "schtasks /Run /TN 'ZeroClaw Daemon'",
        ]
    );
}

#[test]
fn windows_status_queries_task_state_through_powershell() {
    let f = fixture(HostOs::Windows);
    status_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(f.calls(), vec![state_probe()]);
}

#[test]
fn windows_is_running_queries_schtasks_list() {
    let running = fixture_with(
        HostOs::Windows,
        ".zeroclaw",
        &[(
            "schtasks /Query /TN 'ZeroClaw Daemon' /FO LIST",
            stdout("Status: Running\n"),
        )],
        &[],
    );
    assert!(is_running_with(&running.host, &running.config));
    assert_eq!(
        running.calls(),
        vec!["schtasks /Query /TN 'ZeroClaw Daemon' /FO LIST"]
    );
}

#[test]
fn windows_uninstall_ends_then_deletes_task_and_removes_wrappers() {
    let f = fixture(HostOs::Windows);
    let dir = f.config_dir();
    fs::create_dir_all(dir.join("logs")).unwrap();
    fs::write(dir.join("zeroclaw-daemon.cmd"), "").unwrap();
    fs::write(dir.join("logs").join("zeroclaw-daemon.cmd"), "").unwrap();

    uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert!(!dir.join("zeroclaw-daemon.cmd").exists());
    assert!(!dir.join("logs").join("zeroclaw-daemon.cmd").exists());
    assert_eq!(
        f.calls(),
        vec![
            "schtasks /End /TN 'ZeroClaw Daemon'",
            "schtasks /Delete /TN 'ZeroClaw Daemon' /F",
        ]
    );
}
