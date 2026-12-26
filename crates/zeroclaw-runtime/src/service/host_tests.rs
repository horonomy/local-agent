//! Characterization tests: pin the exact command sequence each service action
//! issues on each OS, including the ownership probes that run before any action
//! that loads, starts, reloads, replaces or deletes a definition. Every test
//! injects a recording fake runner and a temp home, so no real service manager
//! or home directory is ever touched. An unscripted probe answers with empty
//! success, which is unverifiable: a test that forgets to script one fails closed.

use super::host::{CommandOutput, CommandRunner, CommandStatus, HostOs, ServiceHost};
use super::identity::{LEGACY_LAUNCHD_LABEL, LEGACY_SYSTEMD_UNIT};
use super::*;
use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::io;
use std::rc::Rc;

type CallLog = Rc<RefCell<Vec<String>>>;
type Scripted = Rc<RefCell<HashMap<String, VecDeque<CommandOutput>>>>;
type ScriptedStatuses = Rc<RefCell<HashMap<String, CommandStatus>>>;

/// Records every spawn as one line and answers from scripted responses. A call with several
/// scripted answers consumes them in order and then repeats the last.
struct RecordingRunner {
    calls: CallLog,
    outputs: Scripted,
    statuses: ScriptedStatuses,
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
        let mut outputs = self.outputs.borrow_mut();
        let scripted = match outputs.get_mut(&line) {
            Some(queue) if queue.len() > 1 => queue.pop_front(),
            Some(queue) => queue.front().cloned(),
            None => None,
        };
        Ok(scripted.unwrap_or(CommandOutput {
            success: true,
            ..CommandOutput::default()
        }))
    }

    fn status(&self, program: &str, args: &[OsString]) -> io::Result<CommandStatus> {
        let line = render_call("[status] ", program, args);
        self.calls.borrow_mut().push(line.clone());
        Ok(self
            .statuses
            .borrow()
            .get(&line)
            .copied()
            .unwrap_or(CommandStatus {
                success: true,
                code: Some(0),
            }))
    }
}

struct Fixture {
    _temp: tempfile::TempDir,
    home: PathBuf,
    calls: CallLog,
    outputs: Scripted,
    statuses: ScriptedStatuses,
    host: ServiceHost,
    config: Config,
    id: ServiceIdentity,
}

fn fixture_with(os: HostOs, config_dir_name: &str) -> Fixture {
    let temp = tempfile::tempdir().expect("tempdir");
    let home = temp.path().join("home");
    fs::create_dir_all(home.join(config_dir_name)).expect("create fake home and config dir");
    let calls: CallLog = Rc::default();
    let outputs: Scripted = Rc::default();
    let statuses: ScriptedStatuses = Rc::default();
    let runner = RecordingRunner {
        calls: Rc::clone(&calls),
        outputs: Rc::clone(&outputs),
        statuses: Rc::clone(&statuses),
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
    let id = service_identity(&config).expect("identity");
    Fixture {
        _temp: temp,
        home,
        calls,
        outputs,
        statuses,
        host,
        config,
        id,
    }
}

fn fixture(os: HostOs) -> Fixture {
    fixture_with(os, ".local-agent")
}

impl Fixture {
    fn calls(&self) -> Vec<String> {
        self.calls.borrow().clone()
    }

    fn clear_calls(&self) {
        self.calls.borrow_mut().clear();
    }

    fn script(&self, line: &str, answers: Vec<CommandOutput>) {
        self.outputs
            .borrow_mut()
            .insert(line.to_string(), answers.into());
    }

    fn plist(&self) -> PathBuf {
        self.home
            .join("Library")
            .join("LaunchAgents")
            .join(format!("{}.plist", self.id.launchd_label()))
    }

    fn unit(&self) -> PathBuf {
        self.home
            .join(".config")
            .join("systemd")
            .join("user")
            .join(self.id.systemd_unit())
    }

    fn config_dir(&self) -> PathBuf {
        self.config.config_path.parent().unwrap().to_path_buf()
    }

    fn launchd_target(&self) -> String {
        format!("gui/1000/{}", self.id.launchd_label())
    }

    fn launchd_print(&self) -> String {
        format!("launchctl print gui/1000/{}", self.id.launchd_label())
    }

    fn systemd_show(&self) -> String {
        format!(
            "systemctl --user show {} -p LoadState -p ActiveState -p FragmentPath -p DropInPaths -p ExecStart -p ExecStartPre -p ExecStartPost -p ExecStop -p ExecStopPost -p ExecReload",
            self.id.systemd_unit()
        )
    }

    fn schtasks_query(&self) -> String {
        format!("schtasks /Query /TN '{}' /XML", self.id.windows_task())
    }

    /// `launchctl print` of a loaded job of ours.
    fn launchd_loaded_ours(&self) -> CommandOutput {
        stdout(&format!(
            "gui/1000/{label} = {{\n\tstate = running\n\targuments = {{\n\t\t/opt/zc/bin/zeroclaw\n\t\t--config-dir\n\t\t{dir}\n\t\tservice\n\t\trun-launchd-daemon\n\t}}\n}}\n",
            label = self.id.launchd_label(),
            dir = self.id.canonical_dir(),
        ))
    }

    /// `launchctl print` of a loaded job of the same label serving another directory.
    fn launchd_loaded_foreign(&self) -> CommandOutput {
        stdout(&format!(
            "gui/1000/{label} = {{\n\targuments = {{\n\t\t/bin/other\n\t\t--config-dir\n\t\t/somewhere/else\n\t\tservice\n\t\trun-launchd-daemon\n\t}}\n}}\n",
            label = self.id.launchd_label(),
        ))
    }

    fn launchd_absent(&self) -> CommandOutput {
        failing("Bad request.\nCould not find service \"x\" in domain for port\n")
    }

    fn systemd_loaded_ours(&self) -> CommandOutput {
        stdout(&format!(
            "LoadState=loaded\nFragmentPath={unit}\nDropInPaths=\nExecStart={{ path=/opt/zc/bin/zeroclaw ; argv[]=/opt/zc/bin/zeroclaw --config-dir {dir} daemon ; ignore_errors=no }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n",
            unit = self.unit().display(),
            dir = self.id.canonical_dir(),
        ))
    }

    fn systemd_loaded_foreign(&self) -> CommandOutput {
        stdout(&format!(
            "LoadState=loaded\nFragmentPath={unit}\nDropInPaths=\nExecStart={{ path=/bin/other ; argv[]=/bin/other daemon ; ignore_errors=no }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n",
            unit = self.unit().display(),
        ))
    }

    fn systemd_absent(&self) -> CommandOutput {
        stdout("LoadState=not-found\n")
    }

    fn task_xml_ours(&self) -> CommandOutput {
        stdout(&format!(
            "<Task><Actions><Exec><Command>C:\\zc\\zeroclaw.exe</Command><Arguments>--config-dir &quot;{}&quot; service run-windows-daemon</Arguments></Exec></Actions></Task>",
            self.id.canonical_dir()
        ))
    }

    fn task_absent(&self) -> CommandOutput {
        failing("ERROR: The system cannot find the file specified.")
    }
}

/// `launchctl list` with a header and no job of ours: a positive answer that nothing runs.
const LAUNCHCTL_LIST_IDLE: &str = "PID\tStatus\tLabel\n";

fn stdout(text: &str) -> CommandOutput {
    CommandOutput {
        success: true,
        stdout: text.as_bytes().to_vec(),
        stderr: Vec::new(),
    }
}

fn failing(stderr: &str) -> CommandOutput {
    CommandOutput {
        success: false,
        stdout: Vec::new(),
        stderr: stderr.as_bytes().to_vec(),
    }
}

const LINGER_PROBE: &str = "loginctl show-user 1000 --property=Linger";

// ---------------------------------------------------------------- identity

#[test]
fn unit_names_are_product_specific_and_never_the_shared_upstream_names() {
    for os in [HostOs::Macos, HostOs::Linux, HostOs::Windows] {
        let f = fixture(os);
        for name in [
            f.id.launchd_label(),
            f.id.systemd_unit(),
            f.id.windows_task(),
        ] {
            assert!(!name.to_lowercase().contains("zeroclaw"), "{name}");
        }
        assert_ne!(f.id.launchd_label(), LEGACY_LAUNCHD_LABEL);
        assert_ne!(f.id.systemd_unit(), LEGACY_SYSTEMD_UNIT);
    }
}

#[test]
fn two_config_dirs_get_two_units() {
    let a = fixture_with(HostOs::Linux, ".local-agent");
    let b = fixture_with(HostOs::Linux, ".local-agent-work");
    assert_ne!(a.id.systemd_unit(), b.id.systemd_unit());
}

// ---------------------------------------------------------------- macOS

#[test]
fn macos_install_probes_first_then_writes_the_plist_and_spawns_nothing_else() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(f.calls(), vec![f.launchd_print()]);
    let plist = fs::read_to_string(f.plist()).unwrap();
    assert!(plist.contains(&format!("<string>{}</string>", f.id.launchd_label())));
    assert!(plist.contains("/opt/zc/bin/zeroclaw"));
    assert!(plist.contains(&format!("<string>{}</string>", f.id.canonical_dir())));
    assert!(f.config_dir().join("logs").is_dir());
}

#[test]
fn macos_install_refuses_a_foreign_plist_at_the_destination_even_when_nothing_is_loaded() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    fs::create_dir_all(f.plist().parent().unwrap()).unwrap();
    let foreign = format!(
        "<plist><dict>\n  <key>Label</key>\n  <string>{LEGACY_LAUNCHD_LABEL}</string>\n</dict></plist>"
    );
    fs::write(f.plist(), &foreign).unwrap();

    assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(fs::read_to_string(f.plist()).unwrap(), foreign);
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

#[test]
fn macos_unverifiable_launchctl_output_refuses_and_changes_nothing() {
    // No scripted answer: launchctl "succeeds" with no output, which cannot be verified.
    let f = fixture(HostOs::Macos);
    assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(!f.plist().exists());
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

#[test]
fn macos_start_kickstarts_a_job_of_ours_that_is_already_loaded() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);

    start_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.launchd_print(),
            f.launchd_print(),
            format!("launchctl kickstart {}", f.launchd_target()),
        ]
    );
}

#[test]
fn macos_start_refuses_a_loaded_job_running_another_executable_than_the_plist() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    let other_exe = stdout(
        &f.launchd_loaded_ours()
            .text()
            .replace("/opt/zc/bin/zeroclaw", "/tmp/other/zeroclaw"),
    );
    f.script(&f.launchd_print(), vec![other_exe]);

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(
        !f.calls()
            .iter()
            .any(|call| call.starts_with("launchctl kickstart"))
    );
}

#[test]
fn macos_start_bootstraps_an_unloaded_job_into_the_user_domain_and_reverifies() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    // Not loaded when asked twice (ownership probe, then the loaded-state probe); loaded after.
    f.script(
        &f.launchd_print(),
        vec![
            f.launchd_absent(),
            f.launchd_absent(),
            f.launchd_loaded_ours(),
        ],
    );

    start_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.launchd_print(),
            f.launchd_print(),
            format!("launchctl enable {}", f.launchd_target()),
            format!("launchctl bootstrap gui/1000 {}", f.plist().display()),
            f.launchd_print(),
        ]
    );
}

#[test]
fn macos_start_leaves_the_job_alone_and_does_not_start_when_launchd_holds_a_different_definition() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    // Nothing loaded before the bootstrap; afterwards launchd reports another definition.
    f.script(
        &f.launchd_print(),
        vec![
            f.launchd_absent(),
            f.launchd_absent(),
            f.launchd_loaded_foreign(),
        ],
    );

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());

    // The mismatch is not a verification, so nothing is unloaded and nothing is started: the job is
    // left exactly as launchd holds it for the owner to inspect.
    let calls = f.calls();
    assert!(!calls.iter().any(|c| c.starts_with("launchctl kickstart")));
    assert!(!calls.iter().any(|c| c.starts_with("launchctl bootout")));
}

#[test]
fn macos_start_never_reaches_the_load_for_a_foreign_definition_on_disk() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    // A forged file: a comment repeats our label and arguments, the effective Label is another's.
    let ours = fs::read_to_string(f.plist()).unwrap();
    let forged = ours.replacen(
        &format!("<string>{}</string>", f.id.launchd_label()),
        &format!(
            "<string>{LEGACY_LAUNCHD_LABEL}</string>\n  <!-- {} -->",
            f.id.launchd_label()
        ),
        1,
    );
    fs::write(f.plist(), &forged).unwrap();
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(fs::read_to_string(f.plist()).unwrap(), forged);
    assert!(
        !f.calls()
            .iter()
            .any(|c| c.contains("bootstrap") || c.contains("kickstart") || c.contains("enable")),
        "{:?}",
        f.calls()
    );
    assert!(
        !f.calls()
            .iter()
            .any(|call| call.contains(LEGACY_LAUNCHD_LABEL))
    );
}

#[test]
fn macos_actions_refuse_to_run_as_root_before_any_launchctl_mutation() {
    let mut f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).ok();
    f.host.uid = Some(0);
    f.clear_calls();

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(stop_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(restart_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(
        f.calls().is_empty(),
        "no launchctl may run as root: {:?}",
        f.calls()
    );
}

#[test]
fn macos_start_refuses_when_not_installed() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

#[test]
fn macos_stop_disables_then_boots_out_the_verified_label_and_ignores_failures() {
    let f = fixture(HostOs::Macos);
    f.script(
        &f.launchd_print(),
        vec![f.launchd_loaded_ours(), f.launchd_absent()],
    );
    f.script(
        &format!("launchctl disable {}", f.launchd_target()),
        vec![failing("not loaded")],
    );
    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);
    fs::create_dir_all(f.plist().parent().unwrap()).unwrap();
    fs::write(
        f.plist(),
        super::render_macos_launch_agent_plist(
            Path::new("/opt/zc/bin/zeroclaw"),
            Path::new(f.id.canonical_dir()),
            &f.id.launchd_label(),
        ),
    )
    .unwrap();

    stop_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.launchd_print(),
            format!("launchctl disable {}", f.launchd_target()),
            format!("launchctl bootout {}", f.launchd_target()),
            // The stop is reported only after the manager confirms the job is gone.
            "launchctl list".to_string(),
            // And only after launchd has dropped the registration.
            f.launchd_print(),
        ]
    );
}

#[test]
fn macos_stop_does_nothing_when_no_service_is_installed() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);

    stop_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

#[test]
fn macos_stop_never_touches_a_job_that_is_not_ours() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_loaded_foreign()]);

    assert!(stop_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![f.launchd_print()]);
    assert!(
        !f.calls()
            .iter()
            .any(|call| call.contains(LEGACY_LAUNCHD_LABEL))
    );
}

#[test]
fn macos_restart_stops_then_reverifies_and_bootstraps_afresh() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    // Loaded when the restart starts, gone after the bootout, loaded again after the bootstrap.
    f.script(
        &f.launchd_print(),
        vec![
            f.launchd_loaded_ours(),
            f.launchd_absent(),
            f.launchd_absent(),
            f.launchd_loaded_ours(),
        ],
    );

    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);
    restart_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.launchd_print(),
            format!("launchctl disable {}", f.launchd_target()),
            format!("launchctl bootout {}", f.launchd_target()),
            "launchctl list".to_string(),
            f.launchd_print(),
            f.launchd_print(),
            format!("launchctl enable {}", f.launchd_target()),
            format!("launchctl bootstrap gui/1000 {}", f.plist().display()),
            f.launchd_print(),
        ]
    );
}

#[test]
fn macos_restart_does_not_start_again_while_the_old_job_still_runs() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
    // The bootout was rejected and the job is still listed with a pid.
    f.script(
        "launchctl list",
        vec![stdout(&format!(
            "PID\tStatus\tLabel\n123\t0\t{}\n",
            f.id.launchd_label()
        ))],
    );

    assert!(restart_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(
        !f.calls()
            .iter()
            .any(|call| call.starts_with("launchctl kickstart") || call.contains("bootstrap"))
    );
}

#[test]
fn macos_status_verifies_ownership_then_reads_launchctl_list_for_our_label() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
    f.script(
        "launchctl list",
        vec![stdout(&format!(
            "PID\tStatus\tLabel\n123\t0\t{}\n",
            f.id.launchd_label()
        ))],
    );
    status_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    assert_eq!(
        f.calls(),
        vec![f.launchd_print(), "launchctl list".to_string()]
    );
    assert!(is_running_with(&f.host, &f.config));

    // The shared upstream label does not count as ours.
    let other = fixture(HostOs::Macos);
    other.script(
        "launchctl list",
        vec![stdout(&format!(
            "PID\tStatus\tLabel\n123\t0\t{LEGACY_LAUNCHD_LABEL}\n"
        ))],
    );
    assert!(!is_running_with(&other.host, &other.config));
}

#[test]
fn macos_status_does_not_report_a_foreign_job_as_ours() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_loaded_foreign()]);
    status_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

#[test]
fn macos_uninstall_verifies_stops_then_removes_the_plist() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    assert!(f.plist().exists());
    f.clear_calls();
    f.script(
        &f.launchd_print(),
        vec![f.launchd_loaded_ours(), f.launchd_absent()],
    );
    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);

    uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert!(!f.plist().exists());
    assert_eq!(
        f.calls(),
        vec![
            f.launchd_print(),
            format!("launchctl disable {}", f.launchd_target()),
            format!("launchctl bootout {}", f.launchd_target()),
            // The definition is removed only after the manager no longer reports it running.
            "launchctl list".to_string(),
            f.launchd_print(),
        ]
    );
}

#[test]
fn macos_uninstall_keeps_a_plist_that_changed_since_install_even_with_nothing_loaded() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    let edited = fs::read_to_string(f.plist())
        .unwrap()
        .replace(&f.id.launchd_label(), LEGACY_LAUNCHD_LABEL);
    fs::write(f.plist(), &edited).unwrap();
    f.clear_calls();

    assert!(uninstall_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(fs::read_to_string(f.plist()).unwrap(), edited);
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

// ---------------------------------------------------------------- Linux systemd

#[test]
fn linux_systemd_install_probes_then_writes_unit_reloads_enables_and_probes_linger() {
    let f = fixture(HostOs::Linux);
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    let unit = fs::read_to_string(f.unit()).unwrap();
    assert!(unit.contains(&format!(
        "ExecStart=\"/opt/zc/bin/zeroclaw\" --config-dir \"{}\" daemon",
        f.id.canonical_dir()
    )));
    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            "systemctl --user daemon-reload".to_string(),
            format!("systemctl --user enable {}", f.id.systemd_unit()),
            LINGER_PROBE.to_string(),
        ]
    );
}

#[test]
fn linux_systemd_install_refuses_a_foreign_unit_file_and_a_drop_in_directory() {
    let foreign = fixture(HostOs::Linux);
    foreign.script(&foreign.systemd_show(), vec![foreign.systemd_absent()]);
    fs::create_dir_all(foreign.unit().parent().unwrap()).unwrap();
    fs::write(foreign.unit(), "[Service]\nExecStart=/bin/other daemon\n").unwrap();
    assert!(install_with(&foreign.host, &foreign.config, InitSystem::Systemd).is_err());
    assert_eq!(
        fs::read_to_string(foreign.unit()).unwrap(),
        "[Service]\nExecStart=/bin/other daemon\n"
    );

    let drop_in = fixture(HostOs::Linux);
    drop_in.script(&drop_in.systemd_show(), vec![drop_in.systemd_absent()]);
    let mut dir = drop_in.unit().into_os_string();
    dir.push(".d");
    fs::create_dir_all(&dir).unwrap();
    assert!(install_with(&drop_in.host, &drop_in.config, InitSystem::Systemd).is_err());
    assert!(!drop_in.unit().exists());
}

fn installed_linux() -> Fixture {
    let f = fixture(HostOs::Linux);
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Systemd).unwrap();
    f.clear_calls();
    f.script(&f.systemd_show(), vec![f.systemd_loaded_ours()]);
    f
}

#[test]
fn linux_systemd_start_verifies_before_the_reload_and_again_after_it() {
    let f = installed_linux();
    start_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            "systemctl --user daemon-reload".to_string(),
            f.systemd_show(),
            format!("systemctl --user start {}", f.id.systemd_unit()),
            LINGER_PROBE.to_string(),
        ]
    );
}

#[test]
fn linux_systemd_start_never_reloads_when_the_unit_file_changed_on_disk() {
    let f = installed_linux();
    fs::write(f.unit(), "[Service]\nExecStart=/bin/other daemon\n").unwrap();

    assert!(start_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert_eq!(f.calls(), vec![f.systemd_show()]);
}

#[test]
fn linux_systemd_start_is_withheld_when_the_reload_surfaces_another_definition() {
    let f = installed_linux();
    f.script(
        &f.systemd_show(),
        vec![f.systemd_loaded_ours(), f.systemd_loaded_foreign()],
    );

    assert!(start_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(!f.calls().iter().any(|call| call.contains(" start ")));
}

#[test]
fn linux_systemd_start_failure_stops_before_the_linger_probe() {
    let f = installed_linux();
    f.script(
        &format!("systemctl --user start {}", f.id.systemd_unit()),
        vec![failing("unit not found\n")],
    );
    let err = start_with(&f.host, &f.config, InitSystem::Systemd).unwrap_err();

    assert_eq!(err.to_string(), "Command failed: unit not found");
    assert_eq!(f.calls().len(), 4);
}

#[test]
fn linux_systemd_start_refuses_when_not_installed() {
    let f = fixture(HostOs::Linux);
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);

    assert!(start_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert_eq!(f.calls(), vec![f.systemd_show()]);
}

#[test]
fn linux_systemd_stop_verifies_then_stops_and_ignores_failure() {
    let f = installed_linux();
    f.script(
        &format!("systemctl --user stop {}", f.id.systemd_unit()),
        vec![failing("x")],
    );
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("inactive\n")],
    );
    stop_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            format!("systemctl --user stop {}", f.id.systemd_unit()),
            format!("systemctl --user is-active {}", f.id.systemd_unit()),
        ]
    );
}

#[test]
fn linux_systemd_stop_never_touches_a_unit_that_is_not_ours() {
    let f = fixture(HostOs::Linux);
    f.script(&f.systemd_show(), vec![f.systemd_loaded_foreign()]);

    assert!(stop_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert_eq!(f.calls(), vec![f.systemd_show()]);
    assert!(
        !f.calls()
            .iter()
            .any(|call| call.contains(LEGACY_SYSTEMD_UNIT))
    );
}

#[test]
fn linux_systemd_restart_verifies_reloads_reverifies_then_restarts() {
    let f = installed_linux();
    restart_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            "systemctl --user daemon-reload".to_string(),
            f.systemd_show(),
            format!("systemctl --user restart {}", f.id.systemd_unit()),
        ]
    );
}

#[test]
fn linux_systemd_status_verifies_ownership_then_queries_is_active() {
    let f = installed_linux();
    status_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            format!("systemctl --user is-active {}", f.id.systemd_unit())
        ]
    );
}

#[test]
fn linux_systemd_status_does_not_report_a_foreign_unit_or_a_manager_failure() {
    let f = installed_linux();
    f.script(&f.systemd_show(), vec![f.systemd_loaded_foreign()]);
    status_with(&f.host, &f.config, InitSystem::Systemd).unwrap();
    f.script(&f.systemd_show(), vec![failing("Failed to connect to bus")]);
    status_with(&f.host, &f.config, InitSystem::Systemd).unwrap();
    assert!(
        !f.calls().iter().any(|call| call.contains("is-active")),
        "{:?}",
        f.calls()
    );
}

#[test]
fn linux_systemd_does_not_treat_a_running_unit_with_no_definition_as_absent() {
    let f = installed_linux();
    f.script(
        &f.systemd_show(),
        vec![stdout("LoadState=not-found\nActiveState=active\n")],
    );
    assert!(stop_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
}

#[test]
fn linux_systemd_refuses_a_loaded_unit_that_runs_a_different_executable_than_the_file() {
    let f = installed_linux();
    f.script(
        &f.systemd_show(),
        vec![stdout(&format!(
            "LoadState=loaded\nActiveState=active\nFragmentPath={unit}\nDropInPaths=\nExecStart={{ path=/opt/other/zeroclaw ; argv[]=/opt/other/zeroclaw --config-dir {dir} daemon ; ignore_errors=no }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n",
            unit = f.unit().display(),
            dir = f.id.canonical_dir(),
        ))],
    );
    assert!(stop_with(&f.host, &f.config, InitSystem::Systemd).is_err());
}

#[test]
fn linux_is_running_asks_only_about_our_unit() {
    let f = fixture(HostOs::Linux);
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("active\n")],
    );
    assert!(is_running_with(&f.host, &f.config));
    assert_eq!(
        f.calls(),
        vec![format!(
            "systemctl --user is-active {}",
            f.id.systemd_unit()
        )]
    );
}

#[test]
fn linux_systemd_uninstall_verifies_stops_removes_unit_and_reloads() {
    let f = installed_linux();
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("inactive\n")],
    );
    uninstall_with(&f.host, &f.config, InitSystem::Systemd).unwrap();

    assert!(!f.unit().exists());
    assert_eq!(
        f.calls(),
        vec![
            f.systemd_show(),
            format!("systemctl --user stop {}", f.id.systemd_unit()),
            format!("systemctl --user is-active {}", f.id.systemd_unit()),
            format!("systemctl --user disable {}", f.id.systemd_unit()),
            "systemctl --user daemon-reload".to_string(),
        ]
    );
}

#[test]
fn linux_systemd_uninstall_keeps_the_unit_when_the_state_cannot_be_read() {
    let f = installed_linux();
    // No scripted `is-active` answer: the manager said nothing recognisable after the stop.
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(f.unit().exists());
}

#[test]
fn macos_stop_fails_when_the_manager_still_lists_the_job_or_answers_nothing_readable() {
    for kind in ["listed", "empty", "garbage"] {
        let f = fixture(HostOs::Macos);
        let answer = match kind {
            "listed" => format!("PID\tStatus\tLabel\n123\t0\t{}\n", f.id.launchd_label()),
            "empty" => String::new(),
            _ => "launchctl: oops\n".to_string(),
        };
        f.script(&f.launchd_print(), vec![f.launchd_absent()]);
        install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
        f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
        f.script("launchctl list", vec![stdout(&answer)]);
        assert!(
            stop_with(&f.host, &f.config, InitSystem::Auto).is_err(),
            "{kind}"
        );
    }
}

#[test]
fn macos_stop_fails_while_launchd_still_holds_the_job_without_a_pid() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    // Both launchctl verbs were rejected: the job stays registered between runs (no PID).
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);
    assert!(stop_with(&f.host, &f.config, InitSystem::Auto).is_err());
}

#[test]
fn linux_systemd_accepts_a_distribution_type_level_drop_in_but_not_one_for_this_unit() {
    let f = installed_linux();
    let vendor = "/usr/lib/systemd/user/service.d/10-timeout-abort.conf";
    let show = |paths: &str| {
        stdout(&format!(
            "LoadState=loaded\nActiveState=inactive\nFragmentPath={unit}\nDropInPaths={paths}\nExecStart={{ path=/opt/zc/bin/zeroclaw ; argv[]=/opt/zc/bin/zeroclaw --config-dir {dir} daemon ; ignore_errors=no }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n",
            unit = f.unit().display(),
            dir = f.id.canonical_dir(),
        ))
    };
    f.script(&f.systemd_show(), vec![show(vendor)]);
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("inactive\n")],
    );
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_ok());

    let g = installed_linux();
    g.script(
        &g.systemd_show(),
        vec![stdout(&format!(
            "LoadState=loaded\nActiveState=inactive\nFragmentPath={unit}\nDropInPaths=/etc/systemd/user/{name}.d/override.conf\nExecStart={{ path=/opt/zc/bin/zeroclaw ; argv[]=/opt/zc/bin/zeroclaw --config-dir {dir} daemon ; ignore_errors=no }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n",
            unit = g.unit().display(),
            name = g.id.systemd_unit(),
            dir = g.id.canonical_dir(),
        ))],
    );
    assert!(uninstall_with(&g.host, &g.config, InitSystem::Systemd).is_err());
}

#[test]
fn linux_systemd_stop_fails_while_the_unit_is_deactivating() {
    let f = installed_linux();
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("deactivating\n")],
    );
    assert!(stop_with(&f.host, &f.config, InitSystem::Systemd).is_err());
}

#[test]
fn macos_reinstall_from_another_executable_stops_the_old_job_first() {
    let mut f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    // The first answer is the ownership probe, the second the check that launchd let go of the job.
    f.script(
        &f.launchd_print(),
        vec![f.launchd_loaded_ours(), f.launchd_absent()],
    );
    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);
    f.host.exe = Some(PathBuf::from("/opt/zc2/bin/zeroclaw"));

    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    let calls = f.calls();
    assert!(
        calls.contains(&format!("launchctl bootout {}", f.launchd_target())),
        "{calls:?}"
    );
    assert!(
        fs::read_to_string(f.plist())
            .unwrap()
            .contains("/opt/zc2/bin/zeroclaw")
    );
}

#[test]
fn macos_reinstall_keeps_the_plist_while_launchd_still_holds_the_old_job() {
    let mut f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
    f.script("launchctl list", vec![stdout(LAUNCHCTL_LIST_IDLE)]);
    f.host.exe = Some(PathBuf::from("/opt/zc2/bin/zeroclaw"));

    assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(
        !fs::read_to_string(f.plist())
            .unwrap()
            .contains("/opt/zc2/bin/zeroclaw")
    );
}

#[test]
fn linux_systemd_reinstall_restores_the_previous_unit_when_the_reload_is_rejected() {
    let mut f = installed_linux();
    let before = fs::read_to_string(f.unit()).unwrap();
    f.host.exe = Some(PathBuf::from("/opt/zc2/bin/zeroclaw"));
    f.script(
        "systemctl --user daemon-reload",
        vec![failing("Failed to reload")],
    );

    assert!(install_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert_eq!(fs::read_to_string(f.unit()).unwrap(), before);
}

#[test]
fn linux_systemd_uninstall_restores_the_unit_when_the_final_reload_is_rejected() {
    let f = installed_linux();
    let before = fs::read_to_string(f.unit()).unwrap();
    f.script(
        &format!("systemctl --user is-active {}", f.id.systemd_unit()),
        vec![stdout("inactive\n")],
    );
    f.script(
        "systemctl --user daemon-reload",
        vec![failing("Failed to reload")],
    );

    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert_eq!(fs::read_to_string(f.unit()).unwrap(), before);
}

#[test]
fn linux_systemd_install_refuses_an_executable_path_it_could_not_read_back() {
    let mut f = fixture(HostOs::Linux);
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);
    f.host.exe = Some(PathBuf::from("/opt/a ; b/zeroclaw"));
    assert!(install_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(!f.unit().exists());
}

#[test]
fn linux_systemd_wants_dir_next_to_the_unit_is_not_ours() {
    let f = installed_linux();
    fs::create_dir_all(
        f.unit()
            .parent()
            .unwrap()
            .join(format!("{}.wants", f.id.systemd_unit())),
    )
    .unwrap();
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(f.unit().exists());
}

#[test]
fn linux_systemd_prefix_drop_in_in_another_search_dir_is_not_ours() {
    let f = installed_linux();
    let local_share = f
        .home
        .join(".local/share/systemd/user/local-agent-.service.d");
    fs::create_dir_all(&local_share).unwrap();
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(f.unit().exists());
}

#[test]
fn linux_systemd_uninstall_keeps_a_unit_file_that_changed_with_nothing_loaded() {
    let f = installed_linux();
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);
    fs::write(f.unit(), "[Service]\nExecStart=/bin/other daemon\n").unwrap();

    assert!(uninstall_with(&f.host, &f.config, InitSystem::Systemd).is_err());
    assert!(f.unit().exists());
    assert_eq!(f.calls(), vec![f.systemd_show()]);
}

#[test]
fn linux_systemd_logs_run_journalctl_for_our_unit_with_inherited_stdio() {
    let f = fixture(HostOs::Linux);
    logs_with(&f.host, &f.config, InitSystem::Systemd, 25, true).unwrap();

    assert_eq!(
        f.calls(),
        vec![format!(
            "[status] journalctl --user -u {} -n 25 --no-pager -f",
            f.id.systemd_unit()
        )]
    );
}

// ---------------------------------------------------------------- Linux OpenRC

#[test]
fn linux_openrc_refuses_every_action_without_touching_the_host() {
    let f = fixture(HostOs::Linux);
    assert!(install_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(start_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(stop_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(restart_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(status_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Openrc).is_err());
    assert!(logs_with(&f.host, &f.config, InitSystem::Openrc, 10, false).is_err());

    assert!(f.calls().is_empty(), "{:?}", f.calls());
}

// ---------------------------------------------------------------- Windows
// NOT_VERIFIED on a real Windows host; these pin the injected command sequences only.

fn replaceable_probe(f: &Fixture) -> String {
    format!(
        "[status] powershell -NoProfile -NonInteractive -Command '{}'",
        windows_task_replaceable_command(&f.id.windows_task())
    )
}

fn state_probe(f: &Fixture) -> String {
    format!(
        "[status] powershell -NoProfile -NonInteractive -Command '{}'",
        windows_task_state_command(&f.id.windows_task())
    )
}

#[test]
fn windows_install_probes_checks_replaceable_then_creates_the_task() {
    let f = fixture(HostOs::Windows);
    f.script(&f.schtasks_query(), vec![f.task_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    let action = format!(
        r#""C:\zc\zeroclaw.exe" --config-dir "{}" service run-windows-daemon"#,
        f.id.canonical_dir()
    );
    assert_eq!(
        f.calls(),
        vec![
            f.schtasks_query(),
            replaceable_probe(&f),
            format!(
                "schtasks /Create /TN '{}' /SC ONLOGON /TR '{action}' /RL LIMITED /F",
                f.id.windows_task()
            ),
        ]
    );
}

#[test]
fn windows_install_refuses_when_task_is_not_replaceable() {
    let f = fixture(HostOs::Windows);
    f.script(&f.schtasks_query(), vec![f.task_absent()]);
    f.statuses.borrow_mut().insert(
        replaceable_probe(&f),
        CommandStatus {
            success: false,
            code: Some(6),
        },
    );

    assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![f.schtasks_query(), replaceable_probe(&f)]);
}

#[test]
fn windows_start_stop_restart_verify_the_task_first() {
    let f = fixture(HostOs::Windows);
    f.script(&f.schtasks_query(), vec![f.task_xml_ours()]);
    f.statuses.borrow_mut().insert(
        state_probe(&f),
        CommandStatus {
            success: false,
            code: Some(4),
        },
    );
    start_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    stop_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    restart_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    let task = f.id.windows_task();
    assert_eq!(
        f.calls(),
        vec![
            f.schtasks_query(),
            format!("schtasks /Run /TN '{task}'"),
            f.schtasks_query(),
            format!("schtasks /End /TN '{task}'"),
            state_probe(&f),
            f.schtasks_query(),
            format!("schtasks /End /TN '{task}'"),
            state_probe(&f),
            format!("schtasks /Run /TN '{task}'"),
        ]
    );
}

#[test]
fn windows_never_acts_on_a_task_that_is_not_ours() {
    let f = fixture(HostOs::Windows);
    f.script(
        &f.schtasks_query(),
        vec![stdout(
            "<Task><Actions><Exec><Arguments>--config-dir &quot;D:\\other&quot; service run-windows-daemon</Arguments></Exec></Actions></Task>",
        )],
    );

    assert!(start_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(stop_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert!(uninstall_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![f.schtasks_query(); 3]);
}

#[test]
fn windows_status_verifies_ownership_then_queries_task_state_through_powershell() {
    let f = fixture(HostOs::Windows);
    f.script(&f.schtasks_query(), vec![f.task_xml_ours()]);
    status_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    assert_eq!(f.calls(), vec![f.schtasks_query(), state_probe(&f)]);
}

#[test]
fn windows_is_running_reads_the_numeric_task_state() {
    let f = fixture(HostOs::Windows);
    f.statuses.borrow_mut().insert(
        state_probe(&f),
        CommandStatus {
            success: true,
            code: Some(0),
        },
    );

    assert!(is_running_with(&f.host, &f.config));
    assert_eq!(f.calls(), vec![state_probe(&f)]);
}

#[test]
fn windows_uninstall_verifies_ends_then_deletes_task_and_leaves_the_shared_wrappers() {
    let f = fixture(HostOs::Windows);
    f.script(&f.schtasks_query(), vec![f.task_xml_ours()]);
    f.statuses.borrow_mut().insert(
        state_probe(&f),
        CommandStatus {
            success: false,
            code: Some(4),
        },
    );
    let dir = f.config_dir();
    fs::create_dir_all(dir.join("logs")).unwrap();
    fs::write(dir.join("zeroclaw-daemon.cmd"), "").unwrap();
    fs::write(dir.join("logs").join("zeroclaw-daemon.cmd"), "").unwrap();

    uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap();

    // The wrappers belong to the shared upstream task; another installation may still run them.
    assert!(dir.join("zeroclaw-daemon.cmd").exists());
    assert!(dir.join("logs").join("zeroclaw-daemon.cmd").exists());
    let task = f.id.windows_task();
    assert_eq!(
        f.calls(),
        vec![
            f.schtasks_query(),
            format!("schtasks /End /TN '{task}'"),
            state_probe(&f),
            format!("schtasks /Delete /TN '{task}' /F"),
        ]
    );
}

#[test]
fn uninstall_keeps_the_definition_when_the_service_is_still_running_after_stop() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    install_with(&f.host, &f.config, InitSystem::Auto).unwrap();
    f.clear_calls();
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);
    // The stop was ignored: launchd still lists the job with a PID.
    f.script(
        "launchctl list",
        vec![stdout(&format!(
            "PID\tStatus\tLabel\n123\t0\t{}\n",
            f.id.launchd_label()
        ))],
    );

    let error = uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap_err();

    assert!(error.to_string().contains("still running"), "{error}");
    assert!(f.plist().exists());
}

#[test]
fn a_loaded_job_without_a_definition_on_disk_is_not_authority_to_act() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_loaded_ours()]);

    assert!(stop_with(&f.host, &f.config, InitSystem::Auto).is_err());
    assert_eq!(f.calls(), vec![f.launchd_print()]);
}

// ---------------------------------------------------------------- legacy definitions

#[test]
fn macos_stop_and_uninstall_fail_with_a_notice_when_only_the_shared_legacy_plist_exists() {
    let f = fixture(HostOs::Macos);
    let legacy = f
        .home
        .join("Library")
        .join("LaunchAgents")
        .join(format!("{LEGACY_LAUNCHD_LABEL}.plist"));
    fs::create_dir_all(legacy.parent().unwrap()).unwrap();
    fs::write(&legacy, "<plist/>").unwrap();
    f.script(
        &f.launchd_print(),
        vec![f.launchd_absent(), f.launchd_absent()],
    );

    let stop = stop_with(&f.host, &f.config, InitSystem::Auto).unwrap_err();
    assert!(stop.to_string().contains("earlier build"), "{stop}");
    let uninstall = uninstall_with(&f.host, &f.config, InitSystem::Auto).unwrap_err();
    assert!(
        uninstall.to_string().contains("earlier build"),
        "{uninstall}"
    );

    // Only the read-only probe ran; the shared definition is untouched.
    assert!(f.calls().iter().all(|c| c == &f.launchd_print()));
    assert_eq!(fs::read_to_string(&legacy).unwrap(), "<plist/>");
}

#[test]
fn linux_uninstall_fails_with_a_notice_when_only_the_shared_legacy_unit_exists() {
    let f = fixture(HostOs::Linux);
    let legacy = f
        .home
        .join(".config")
        .join("systemd")
        .join("user")
        .join(LEGACY_SYSTEMD_UNIT);
    fs::create_dir_all(legacy.parent().unwrap()).unwrap();
    fs::write(&legacy, "[Unit]\n").unwrap();
    f.script(&f.systemd_show(), vec![f.systemd_absent()]);

    let error = uninstall_with(&f.host, &f.config, InitSystem::Systemd).unwrap_err();
    assert!(error.to_string().contains("earlier build"), "{error}");
    assert_eq!(f.calls(), vec![f.systemd_show()]);
    assert_eq!(fs::read_to_string(&legacy).unwrap(), "[Unit]\n");
}

#[test]
fn a_symbolic_link_at_the_definition_path_is_never_followed_or_trusted() {
    let f = fixture(HostOs::Macos);
    f.script(&f.launchd_print(), vec![f.launchd_absent()]);
    let target = f.home.join("elsewhere.plist");
    fs::write(&target, "kept").unwrap();
    fs::create_dir_all(f.plist().parent().unwrap()).unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(&target, f.plist()).unwrap();

    #[cfg(unix)]
    {
        assert!(install_with(&f.host, &f.config, InitSystem::Auto).is_err());
        assert_eq!(fs::read_to_string(&target).unwrap(), "kept");
    }
}

#[test]
fn macos_list_state_needs_a_readable_row_and_a_pid_to_count_as_running() {
    let label = "com.horonomy.local-agent.0123456789abcdef";
    let head = "PID\tStatus\tLabel\n";
    assert_eq!(
        launchctl_list_state(&format!("{head}4242\t0\t{label}\n"), label),
        Some(true)
    );
    assert_eq!(
        launchctl_list_state(&format!("{head}-\t0\t{label}\n"), label),
        Some(false)
    );
    // Not listed at all is stopped; a header-less or malformed answer is unknown.
    assert_eq!(
        launchctl_list_state(&format!("{head}4242\t0\tcom.other\n"), label),
        Some(false)
    );
    assert_eq!(launchctl_list_state("", label), None);
    assert_eq!(launchctl_list_state("launchctl: oops\n", label), None);
    assert_eq!(
        launchctl_list_state(&format!("{head}garbage {label}\n"), label),
        None
    );
    assert_eq!(
        launchctl_list_state(&format!("{head}x\t0\t{label}\n"), label),
        None
    );
}
