//! Product-specific service identity and ownership classification (ADR-0002).
//!
//! A service unit is named after this product and the canonical config directory it serves,
//! never after the shared upstream names. Before any action that loads, starts, reloads,
//! replaces or deletes a definition, the build classifies what the service manager and the
//! on-disk definition say about it. Everything here is a pure function of text, so the
//! classification is tested without a service manager.

use anyhow::{Context, Result};
use sha2::{Digest, Sha256};
use std::path::Path;

pub(crate) const LAUNCHD_PREFIX: &str = "com.horonomy.local-agent";
pub(crate) const SYSTEMD_PREFIX: &str = "local-agent";
pub(crate) const WINDOWS_PREFIX: &str = "Local Agent";

/// Hex characters of the config-directory digest used in unit names.
const HASH_LEN: usize = 16;

/// Subcommand the launchd plist runs.
pub(crate) const LAUNCHD_RUNNER: &str = "run-launchd-daemon";
/// Subcommand the Windows scheduled task runs.
pub(crate) const WINDOWS_RUNNER: &str = "run-windows-daemon";

/// Names that earlier builds and other ZeroClaw-derived products use. They may be read to print a
/// notice but are never stopped, unloaded, overwritten or deleted.
#[cfg(test)]
pub(crate) const LEGACY_LAUNCHD_LABEL: &str = "com.zeroclaw.daemon";
#[cfg(test)]
pub(crate) const LEGACY_SYSTEMD_UNIT: &str = "zeroclaw.service";
#[cfg(test)]
pub(crate) const LEGACY_WINDOWS_TASK: &str = "ZeroClaw Daemon";

/// What the service manager or the on-disk definition says about a unit of ours.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Ownership {
    /// Provably this product serving this config directory.
    Ours,
    /// No such unit or definition exists.
    Absent,
    /// A definition exists but belongs to something else (reason names what differs).
    Foreign(String),
    /// A definition may exist but its text cannot be read or parsed; never treated as absent.
    Unverifiable(String),
}

impl Ownership {
    /// Whether the action may proceed on a unit that is either ours or not there yet.
    #[cfg(test)]
    pub(crate) fn permits_install(&self) -> bool {
        matches!(self, Self::Ours | Self::Absent)
    }

    /// Whether start/stop/restart/uninstall may act on the unit.
    #[cfg(test)]
    pub(crate) fn permits_manage(&self) -> bool {
        matches!(self, Self::Ours)
    }
}

/// The unit names derived from one canonical config directory.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct ServiceIdentity {
    canonical_dir: String,
    hash: String,
}

impl ServiceIdentity {
    /// Resolves `config_dir` once, through symlinks. The returned string is written into the
    /// unit and used for every later comparison, so two spellings of one directory agree.
    pub(crate) fn for_config_dir(config_dir: &Path) -> Result<Self> {
        let canonical = std::fs::canonicalize(config_dir).with_context(|| {
            format!(
                "Cannot resolve the config directory {} to a canonical path",
                config_dir.display()
            )
        })?;
        let canonical = canonical
            .to_str()
            .with_context(|| {
                format!(
                    "Config directory {} is not valid UTF-8; the service identity needs a text path",
                    canonical.display()
                )
            })?
            .to_string();
        reject_unsafe_path_text(&canonical)?;
        Ok(Self::from_canonical(canonical))
    }

    pub(crate) fn from_canonical(canonical_dir: String) -> Self {
        let digest = hex::encode(Sha256::digest(canonical_dir.as_bytes()));
        Self {
            hash: digest[..HASH_LEN].to_string(),
            canonical_dir,
        }
    }

    pub(crate) fn canonical_dir(&self) -> &str {
        &self.canonical_dir
    }

    pub(crate) fn launchd_label(&self) -> String {
        format!("{LAUNCHD_PREFIX}.{}", self.hash)
    }

    pub(crate) fn systemd_unit(&self) -> String {
        format!("{SYSTEMD_PREFIX}-{}.service", self.hash)
    }

    pub(crate) fn windows_task(&self) -> String {
        format!("{WINDOWS_PREFIX} {}", self.hash)
    }
}

/// The directory is written into a unit and compared byte for byte later, so text that a service
/// manager or XML reader would interpret instead of carrying through is refused rather than escaped:
/// control characters (a newline changes the unit's line structure), `$` and `%` (expanded when the
/// unit runs), `"` (ends a quoted argument) and, outside Windows, a backslash.
fn reject_unsafe_path_text(path: &str) -> Result<()> {
    let backslash_is_text = cfg!(windows);
    match path.chars().find(|c| {
        c.is_control() || matches!(c, '$' | '%' | '"') || (!backslash_is_text && *c == '\\')
    }) {
        None => Ok(()),
        Some(bad) => anyhow::bail!(
            "The config directory {path:?} contains {bad:?}, which a service definition cannot \
             carry unambiguously. Use a config directory without control characters, `$`, `%`, double quotes or backslashes."
        ),
    }
}

/// `launchctl print gui/<uid>/<label>`: classify the loaded job.
pub(crate) fn classify_launchd_print(
    success: bool,
    output: &str,
    identity: &ServiceIdentity,
) -> Ownership {
    if !success {
        return if output.contains("Could not find service") {
            Ownership::Absent
        } else {
            Ownership::Unverifiable(format!(
                "launchctl print failed without saying the service is missing: {}",
                first_line(output)
            ))
        };
    }
    let label = identity.launchd_label();
    let header_ok = output
        .lines()
        .next()
        .is_some_and(|line| line.trim_end().ends_with(&format!("/{label} = {{")));
    if !header_ok {
        return Ownership::Unverifiable(
            "launchctl print output does not start with the expected job header".into(),
        );
    }
    let Some(args) = launchd_arguments(output) else {
        return Ownership::Unverifiable("launchctl print output has no arguments block".into());
    };
    if runs_ours(&args, identity.canonical_dir(), "service", LAUNCHD_RUNNER) {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "job {label} does not run `--config-dir {}` with the service runner",
            identity.canonical_dir()
        ))
    }
}

fn launchd_arguments(output: &str) -> Option<Vec<String>> {
    let mut lines = output.lines();
    for line in lines.by_ref() {
        if line.trim() == "arguments = {" {
            let mut args = Vec::new();
            for arg in lines {
                let arg = arg.trim();
                if arg == "}" {
                    return Some(args);
                }
                args.push(arg.to_string());
            }
            return None;
        }
    }
    None
}

/// `argv` carries `--config-dir <dir>` followed by `<command> <runner>`.
fn runs_ours(argv: &[String], dir: &str, command: &str, runner: &str) -> bool {
    argv.windows(4)
        .any(|w| w[0] == "--config-dir" && w[1] == dir && w[2] == command && w[3] == runner)
}

/// `systemctl --user show <unit> -p LoadState -p FragmentPath -p DropInPaths -p ExecStart`.
pub(crate) fn classify_systemd_show(
    success: bool,
    output: &str,
    identity: &ServiceIdentity,
) -> Ownership {
    if !success {
        return Ownership::Unverifiable(format!("systemctl show failed: {}", first_line(output)));
    }
    let load_state = property(output, "LoadState");
    match load_state {
        Some("not-found") => return Ownership::Absent,
        Some("loaded") => {}
        other => {
            return Ownership::Unverifiable(format!(
                "systemctl reported LoadState={}",
                other.unwrap_or("<missing>")
            ));
        }
    }
    if property(output, "DropInPaths").is_some_and(|paths| !paths.is_empty()) {
        return Ownership::Unverifiable(
            "the unit has drop-in overrides that can change what it runs".into(),
        );
    }
    let Some(exec) = property(output, "ExecStart") else {
        return Ownership::Unverifiable("systemctl show has no ExecStart".into());
    };
    let Some(argv) = exec
        .split_once("argv[]=")
        .and_then(|(_, rest)| rest.split_once(" ; "))
        .map(|(argv, _)| argv)
    else {
        return Ownership::Unverifiable("ExecStart has no readable argv".into());
    };
    // argv is space-joined, so compare the tail as one string to keep spaces in the directory.
    let tail = format!(" --config-dir {} daemon", identity.canonical_dir());
    if argv.ends_with(&tail) {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "unit {} does not run `daemon` with `--config-dir {}`",
            identity.systemd_unit(),
            identity.canonical_dir()
        ))
    }
}

/// `schtasks /Query /TN <name> /XML`.
pub(crate) fn classify_schtasks_xml(
    success: bool,
    output: &str,
    identity: &ServiceIdentity,
) -> Ownership {
    if !success {
        return if output.contains("cannot find the file specified")
            || output.contains("does not exist")
        {
            Ownership::Absent
        } else {
            Ownership::Unverifiable(format!("schtasks failed: {}", first_line(output)))
        };
    }
    let Some(arguments) = xml_element(output, "Arguments") else {
        return Ownership::Unverifiable("task XML has no Arguments element".into());
    };
    let arguments = arguments.replace("&quot;", "\"").replace("&amp;", "&");
    let expected = format!(
        "--config-dir \"{}\" service {WINDOWS_RUNNER}",
        identity.canonical_dir()
    );
    if arguments.contains(&expected) {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "task {} does not run `{expected}`",
            identity.windows_task()
        ))
    }
}

/// The LaunchAgent plist already on disk.
pub(crate) fn classify_plist_text(text: &str, identity: &ServiceIdentity) -> Ownership {
    let label = identity.launchd_label();
    let dir = super::xml_escape(identity.canonical_dir());
    let has_label = text.contains(&format!("<key>Label</key>\n  <string>{label}</string>"));
    let has_args = text.contains(&format!(
        "<string>--config-dir</string>\n    <string>{dir}</string>\n    <string>service</string>\n    <string>{LAUNCHD_RUNNER}</string>"
    ));
    if !text.contains("<key>Label</key>") {
        return Ownership::Unverifiable("the plist has no Label".into());
    }
    if has_label && has_args {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "the plist is not {label} running `--config-dir {}`",
            identity.canonical_dir()
        ))
    }
}

/// The systemd unit file already on disk.
pub(crate) fn classify_unit_file_text(text: &str, identity: &ServiceIdentity) -> Ownership {
    let Some(exec) = text.lines().find_map(|l| l.strip_prefix("ExecStart=")) else {
        return Ownership::Unverifiable("the unit file has no ExecStart".into());
    };
    let tail = format!(
        " --config-dir {} daemon",
        super::systemd_quote(identity.canonical_dir())
    );
    if exec.ends_with(&tail) {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "the unit file does not run `daemon` with `--config-dir {}`",
            identity.canonical_dir()
        ))
    }
}

fn property<'a>(output: &'a str, key: &str) -> Option<&'a str> {
    output
        .lines()
        .find_map(|line| line.strip_prefix(key)?.strip_prefix('='))
}

fn xml_element<'a>(xml: &'a str, name: &str) -> Option<&'a str> {
    let open = format!("<{name}>");
    let close = format!("</{name}>");
    let start = xml.find(&open)? + open.len();
    let end = xml[start..].find(&close)? + start;
    Some(&xml[start..end])
}

fn first_line(text: &str) -> String {
    text.lines().next().unwrap_or("").trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn identity() -> ServiceIdentity {
        ServiceIdentity::from_canonical("/Users/a b/.local-agent".to_string())
    }

    fn launchd_print(args: &[&str]) -> String {
        let label = identity().launchd_label();
        let body: String = args.iter().map(|a| format!("\t\t{a}\n")).collect();
        format!("gui/501/{label} = {{\n\tstate = running\n\targuments = {{\n{body}\t}}\n}}\n")
    }

    #[test]
    fn names_are_product_specific_and_stable() {
        let id = identity();
        assert!(id.launchd_label().starts_with("com.horonomy.local-agent."));
        assert!(id.systemd_unit().starts_with("local-agent-"));
        assert!(id.systemd_unit().ends_with(".service"));
        assert!(id.windows_task().starts_with("Local Agent "));
        assert_eq!(
            id,
            ServiceIdentity::from_canonical(id.canonical_dir().to_string())
        );
        for name in [id.launchd_label(), id.systemd_unit(), id.windows_task()] {
            assert!(!name.to_lowercase().contains("zeroclaw"), "{name}");
        }
    }

    #[test]
    fn names_carry_a_sixteen_hex_digit_digest_of_the_config_dir() {
        let id = identity();
        let hash = id.launchd_label();
        let hash = hash.rsplit('.').next().unwrap();
        assert_eq!(hash.len(), 16);
        assert!(hash.chars().all(|c| c.is_ascii_hexdigit()), "{hash}");
        assert!(id.systemd_unit().contains(hash));
        assert!(id.windows_task().ends_with(hash));
    }

    #[test]
    fn different_config_dirs_never_share_a_name() {
        let other = ServiceIdentity::from_canonical("/Users/a b/.other".to_string());
        assert_ne!(identity().launchd_label(), other.launchd_label());
        assert_ne!(identity().systemd_unit(), other.systemd_unit());
    }

    #[test]
    fn unsafe_path_text_is_rejected_not_escaped() {
        for bad in [
            "/Users/a/.la\nExecStart=/bin/sh",
            "/Users/a/${HOME}/cfg",
            "/Users/a/%h/cfg",
            "/Users/a/\"quoted\"",
            "/Users/a/tab\tdir",
            "/Users/a/nul\u{0}dir",
        ] {
            assert!(
                reject_unsafe_path_text(bad).is_err(),
                "{bad:?} must be refused"
            );
        }
        for fine in [
            "/Users/a b/.local-agent",
            "/home/u/.config/local-agent",
            "/opt/ünï/cfg",
        ] {
            assert!(reject_unsafe_path_text(fine).is_ok(), "{fine:?} must pass");
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_config_dir_with_unsafe_text_gets_no_identity() {
        let tmp = tempfile::tempdir().unwrap();
        let bad = tmp.path().join("a$b");
        std::fs::create_dir(&bad).unwrap();
        assert!(ServiceIdentity::for_config_dir(&bad).is_err());
        let newline = tmp.path().join("x\ny");
        std::fs::create_dir(&newline).unwrap();
        assert!(ServiceIdentity::for_config_dir(&newline).is_err());
    }

    #[test]
    fn legacy_names_are_never_derived() {
        let id = identity();
        assert_ne!(id.launchd_label(), LEGACY_LAUNCHD_LABEL);
        assert_ne!(id.systemd_unit(), LEGACY_SYSTEMD_UNIT);
        assert_ne!(id.windows_task(), LEGACY_WINDOWS_TASK);
    }

    #[test]
    fn canonical_dir_resolves_symlinks_once() {
        let tmp = tempfile::tempdir().unwrap();
        let real = tmp.path().join("real");
        std::fs::create_dir(&real).unwrap();
        #[cfg(unix)]
        {
            let link = tmp.path().join("link");
            std::os::unix::fs::symlink(&real, &link).unwrap();
            assert_eq!(
                ServiceIdentity::for_config_dir(&link).unwrap(),
                ServiceIdentity::for_config_dir(&real).unwrap()
            );
        }
        assert!(ServiceIdentity::for_config_dir(&tmp.path().join("missing")).is_err());
    }

    #[test]
    fn launchd_print_of_our_job_is_ours() {
        let out = launchd_print(&[
            "/bin/zeroclaw",
            "--config-dir",
            "/Users/a b/.local-agent",
            "service",
            "run-launchd-daemon",
        ]);
        assert_eq!(
            classify_launchd_print(true, &out, &identity()),
            Ownership::Ours
        );
    }

    #[test]
    fn launchd_print_of_another_config_dir_is_foreign() {
        let out = launchd_print(&[
            "/bin/zeroclaw",
            "--config-dir",
            "/Users/someone/else",
            "service",
            "run-launchd-daemon",
        ]);
        assert!(matches!(
            classify_launchd_print(true, &out, &identity()),
            Ownership::Foreign(_)
        ));
    }

    #[test]
    fn launchd_missing_service_is_absent_and_other_failures_are_not() {
        let missing = "Bad request.\nCould not find service \"x\" in domain for port\n";
        assert_eq!(
            classify_launchd_print(false, missing, &identity()),
            Ownership::Absent
        );
        assert!(matches!(
            classify_launchd_print(false, "Operation not permitted\n", &identity()),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn unparseable_launchd_output_is_never_absent() {
        for out in ["", "garbage\n", "gui/501/x = {\n}\n"] {
            assert!(
                matches!(
                    classify_launchd_print(true, out, &identity()),
                    Ownership::Unverifiable(_)
                ),
                "{out:?}"
            );
        }
        // A job with the right label but no arguments block cannot be verified.
        let label = identity().launchd_label();
        let out = format!("gui/501/{label} = {{\n\tstate = running\n}}\n");
        assert!(matches!(
            classify_launchd_print(true, &out, &identity()),
            Ownership::Unverifiable(_)
        ));
    }

    fn systemd_show(load: &str, drop_ins: &str, argv: &str) -> String {
        format!(
            "LoadState={load}\nFragmentPath=/h/.config/systemd/user/u.service\nDropInPaths={drop_ins}\nExecStart={{ path=/bin/zeroclaw ; argv[]={argv} ; ignore_errors=no ; start_time=[n/a] }}\n"
        )
    }

    #[test]
    fn systemd_show_classification() {
        let id = identity();
        let ours = systemd_show(
            "loaded",
            "",
            "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon",
        );
        assert_eq!(classify_systemd_show(true, &ours, &id), Ownership::Ours);

        let foreign = systemd_show("loaded", "", "/bin/zeroclaw daemon");
        assert!(matches!(
            classify_systemd_show(true, &foreign, &id),
            Ownership::Foreign(_)
        ));

        let drop_in = systemd_show(
            "loaded",
            "/h/.config/systemd/user/u.service.d/o.conf",
            "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon",
        );
        assert!(matches!(
            classify_systemd_show(true, &drop_in, &id),
            Ownership::Unverifiable(_)
        ));

        assert_eq!(
            classify_systemd_show(true, "LoadState=not-found\n", &id),
            Ownership::Absent
        );
        assert!(matches!(
            classify_systemd_show(false, "Failed to connect to bus\n", &id),
            Ownership::Unverifiable(_)
        ));
        assert!(matches!(
            classify_systemd_show(true, "LoadState=masked\n", &id),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn schtasks_xml_classification() {
        let id = identity();
        let xml = |args: &str| {
            format!(
                "<Task><Actions><Exec><Command>c:\\z.exe</Command><Arguments>{args}</Arguments></Exec></Actions></Task>"
            )
        };
        let ours =
            xml("--config-dir &quot;/Users/a b/.local-agent&quot; service run-windows-daemon");
        assert_eq!(classify_schtasks_xml(true, &ours, &id), Ownership::Ours);
        let foreign = xml("--config-dir &quot;D:\\other&quot; service run-windows-daemon");
        assert!(matches!(
            classify_schtasks_xml(true, &foreign, &id),
            Ownership::Foreign(_)
        ));
        assert_eq!(
            classify_schtasks_xml(
                false,
                "ERROR: The system cannot find the file specified.",
                &id
            ),
            Ownership::Absent
        );
        assert!(matches!(
            classify_schtasks_xml(true, "<Task/>", &id),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn on_disk_definitions_are_classified_before_any_load_or_delete() {
        let id = identity();
        let plist = super::super::render_macos_launch_agent_plist(
            Path::new("/bin/zeroclaw"),
            Path::new(id.canonical_dir()),
            &id.launchd_label(),
        );
        assert_eq!(classify_plist_text(&plist, &id), Ownership::Ours);
        let legacy = plist.replace(&id.launchd_label(), LEGACY_LAUNCHD_LABEL);
        assert!(matches!(
            classify_plist_text(&legacy, &id),
            Ownership::Foreign(_)
        ));
        assert!(matches!(
            classify_plist_text("not a plist", &id),
            Ownership::Unverifiable(_)
        ));

        let unit = "[Service]\nExecStart=\"/bin/zeroclaw\" --config-dir \"/Users/a b/.local-agent\" daemon\n";
        assert_eq!(classify_unit_file_text(unit, &id), Ownership::Ours);
        assert!(matches!(
            classify_unit_file_text("[Service]\nExecStart=/bin/zeroclaw daemon\n", &id),
            Ownership::Foreign(_)
        ));
        assert!(matches!(
            classify_unit_file_text("[Unit]\n", &id),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn ownership_gates() {
        assert!(Ownership::Ours.permits_manage() && Ownership::Ours.permits_install());
        assert!(Ownership::Absent.permits_install() && !Ownership::Absent.permits_manage());
        for blocked in [
            Ownership::Foreign("x".into()),
            Ownership::Unverifiable("x".into()),
        ] {
            assert!(!blocked.permits_install() && !blocked.permits_manage());
        }
    }
}
