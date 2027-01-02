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
pub(crate) const LEGACY_LAUNCHD_LABEL: &str = "com.zeroclaw.daemon";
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
/// unit runs), `;` (systemd's `ExecStart` display separates commands with ` ; `), `"` (ends a quoted argument) and, outside Windows, a backslash.
pub(crate) fn reject_unsafe_path_text(path: &str) -> Result<()> {
    let backslash_is_text = cfg!(windows);
    match path.chars().find(|c| {
        c.is_control() || matches!(c, '$' | '%' | '"' | ';') || (!backslash_is_text && *c == '\\')
    }) {
        None => Ok(()),
        Some(bad) => anyhow::bail!(
            "The config directory {path:?} contains {bad:?}, which a service definition cannot \
             carry unambiguously. Use a config directory without control characters, `$`, `%`, `;`, double quotes or backslashes."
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
    // launchd's `program` is what actually runs when it differs from argv[0].
    let program = output
        .lines()
        .find_map(|line| line.trim().strip_prefix("program = "));
    if let Some(program) = program
        && args.first().map(String::as_str) != Some(program)
    {
        return Ownership::Foreign(format!(
            "job {label} runs program {program}, not the executable in its arguments"
        ));
    }
    if runs_exactly(&args, identity.canonical_dir(), "service", LAUNCHD_RUNNER) {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "job {label} does not run `--config-dir {}` with the service runner",
            identity.canonical_dir()
        ))
    }
}

/// argv[0] of the loaded job.
pub(crate) fn launchd_loaded_executable(output: &str) -> Option<String> {
    launchd_arguments(output)?.into_iter().next()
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

/// `argv` is exactly `<absolute executable> --config-dir <dir> <command> <runner>`: nothing before,
/// after or between, so a foreign program that merely carries the four tail words is not ours.
fn runs_exactly(argv: &[String], dir: &str, command: &str, runner: &str) -> bool {
    matches!(
        argv,
        [exe, flag, d, cmd, run]
            if exe.starts_with('/') && flag == "--config-dir" && d == dir && cmd == command && run == runner
    )
}

/// `systemctl --user show <unit> -p LoadState -p FragmentPath -p DropInPaths -p ExecStart` plus the Exec hook properties.
///
/// Loaded and ours only when systemd loaded exactly `unit_file` (the definition verified on disk),
/// reports an empty `DropInPaths`, and its single command is `<exe> --config-dir <dir> daemon`
/// with an executable that matches `path=`.
pub(crate) fn classify_systemd_show(
    success: bool,
    output: &str,
    identity: &ServiceIdentity,
    unit_file: &Path,
) -> Ownership {
    if !success {
        return Ownership::Unverifiable(format!("systemctl show failed: {}", first_line(output)));
    }
    let load_state = property(output, "LoadState");
    match load_state {
        // A running unit whose file was removed can still report `not-found` after a reload; it is
        // absent only when nothing of it is still running or stopping.
        Some("not-found") => {
            return match property(output, "ActiveState") {
                Some("active" | "activating" | "deactivating" | "reloading") => {
                    Ownership::Unverifiable(
                        "the unit definition is gone but systemd still reports it running".into(),
                    )
                }
                _ => Ownership::Absent,
            };
        }
        Some("loaded") => {}
        other => {
            return Ownership::Unverifiable(format!(
                "systemctl reported LoadState={}",
                other.unwrap_or("<missing>")
            ));
        }
    }
    match property(output, "FragmentPath") {
        Some(fragment) if Path::new(fragment) == unit_file => {}
        Some(fragment) => {
            return Ownership::Foreign(format!(
                "systemd loaded {} from {fragment}, not from {}",
                identity.systemd_unit(),
                unit_file.display()
            ));
        }
        None => return Ownership::Unverifiable("systemctl show has no FragmentPath".into()),
    }
    match property(output, "DropInPaths") {
        Some("") => {}
        // A distribution's own type-level drop-in (Fedora ships one under
        // /usr/lib/systemd/user/service.d) applies to every user service and is not this
        // unit's; any other drop-in can change what it runs.
        Some(paths)
            if paths
                .split_whitespace()
                .all(|p| is_vendor_type_level_drop_in(Path::new(p))) => {}
        Some(_) => {
            return Ownership::Unverifiable(
                "the unit has drop-in overrides that can change what it runs".into(),
            );
        }
        None => return Ownership::Unverifiable("systemctl show has no DropInPaths".into()),
    }
    // Hooks the unit file on disk does not carry would run from a cached definition on stop/reload.
    for hook in [
        "ExecStartPre",
        "ExecStartPost",
        "ExecStop",
        "ExecStopPost",
        "ExecReload",
    ] {
        match property(output, hook) {
            Some("") => {}
            Some(_) => {
                return Ownership::Foreign(format!(
                    "the loaded unit carries {hook} commands this build does not write"
                ));
            }
            // systemd prints one line per command and nothing at all for an empty list, so a
            // missing line is the ordinary hook-free unit; a non-empty hook is always printed.
            None => {}
        }
    }
    let Some(exec) = property(output, "ExecStart") else {
        return Ownership::Unverifiable("systemctl show has no ExecStart".into());
    };
    // One command only: a second `argv[]=` is a second ExecStart entry.
    if exec.matches("argv[]=").count() != 1 {
        return Ownership::Foreign("the unit does not run exactly one command".into());
    }
    let Some(exe) = exec
        .split_once("path=")
        .and_then(|(_, rest)| rest.split_once(" ; "))
        .map(|(exe, _)| exe)
    else {
        return Ownership::Unverifiable("ExecStart has no readable path".into());
    };
    let Some(argv) = exec
        .split_once("argv[]=")
        .and_then(|(_, rest)| rest.split_once(" ; "))
        .map(|(argv, _)| argv)
    else {
        return Ownership::Unverifiable("ExecStart has no readable argv".into());
    };
    // argv is space-joined, so compare it as one string to keep spaces in the directory.
    let expected = format!("{exe} --config-dir {} daemon", identity.canonical_dir());
    if argv == expected {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "unit {} does not run `daemon` with `--config-dir {}`",
            identity.systemd_unit(),
            identity.canonical_dir()
        ))
    }
}

/// A drop-in directory (or a file in one) that the distribution installs for every user service:
/// `service.d` under the vendor unit trees, never one named for this unit.
pub(crate) fn is_vendor_type_level_drop_in(path: &Path) -> bool {
    const VENDOR: [&str; 3] = ["/usr/lib/systemd/", "/lib/systemd/", "/usr/share/systemd/"];
    VENDOR.iter().any(|root| path.starts_with(root))
        && path
            .ancestors()
            .any(|dir| dir.file_name().is_some_and(|name| name == "service.d"))
}

/// The executable systemd reports for the loaded unit's single `ExecStart`.
pub(crate) fn systemd_loaded_executable(output: &str) -> Option<String> {
    let exec = property(output, "ExecStart")?;
    exec.split_once("path=")
        .and_then(|(_, rest)| rest.split_once(" ; "))
        .map(|(exe, _)| exe.to_string())
}

/// The executable the unit file on disk names (the one this build wrote).
pub(crate) fn unit_file_executable(text: &str) -> Option<String> {
    unit_executable(text)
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
    // One action only (no ComHandler, SendEmail or ShowMessage beside it), and its arguments are
    // exactly ours (not merely contain ours).
    let only_one_exec = xml_element(output, "Actions").is_some_and(|actions| {
        actions.matches("<Exec>").count() == 1 && {
            let start = actions.find("<Exec>").unwrap_or(0);
            let end = actions
                .find("</Exec>")
                .map_or(actions.len(), |end| end + "</Exec>".len());
            format!("{}{}", &actions[..start], &actions[end..])
                .trim()
                .is_empty()
        }
    });
    if only_one_exec && arguments == expected {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "task {} does not run `{expected}`",
            identity.windows_task()
        ))
    }
}

/// The LaunchAgent plist already on disk. Ours only when it is byte for byte what this build
/// writes for this identity and the executable it names, so a comment, a second `<dict>` or a
/// different `Label` cannot be mistaken for ours by a substring match.
pub(crate) fn classify_plist_text(text: &str, identity: &ServiceIdentity) -> Ownership {
    let Some(exe) = plist_executable(text) else {
        return Ownership::Unverifiable("the plist does not name a readable executable".into());
    };
    let expected = super::render_macos_launch_agent_plist(
        Path::new(&exe),
        Path::new(identity.canonical_dir()),
        &identity.launchd_label(),
    );
    if text == expected {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "the plist is not exactly the {} definition this build writes for `--config-dir {}`",
            identity.launchd_label(),
            identity.canonical_dir()
        ))
    }
}

/// The one value of a plist that varies between installs of the same identity: the executable.
pub(crate) fn plist_executable(text: &str) -> Option<String> {
    const OPEN: &str = "<key>ProgramArguments</key>\n  <array>\n    <string>";
    let (_, rest) = text.split_once(OPEN)?;
    let (raw, _) = rest.split_once("</string>")?;
    Some(xml_unescape(raw))
}

/// Inverse of `super::xml_escape`; `&amp;` is last so `&amp;lt;` stays `&lt;`.
fn xml_unescape(raw: &str) -> String {
    raw.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

/// The systemd unit file already on disk. Ours only when it is byte for byte what this build writes
/// for this identity and the executable it names; a second or reset `ExecStart=`, an `ExecStartPre=`,
/// an `[Install]` alias or any other addition makes it foreign.
pub(crate) fn classify_unit_file_text(text: &str, identity: &ServiceIdentity) -> Ownership {
    let Some(exe) = unit_executable(text) else {
        return Ownership::Unverifiable(
            "the unit file has no readable quoted ExecStart executable".into(),
        );
    };
    let expected = super::render_systemd_unit(Path::new(&exe), identity);
    if text == expected {
        Ownership::Ours
    } else {
        Ownership::Foreign(format!(
            "the unit file is not exactly the {} definition this build writes for `--config-dir {}`",
            identity.systemd_unit(),
            identity.canonical_dir()
        ))
    }
}

/// The executable of the first `ExecStart=` line, undoing `super::systemd_quote`.
fn unit_executable(text: &str) -> Option<String> {
    let value = text
        .lines()
        .find_map(|line| line.strip_prefix("ExecStart="))?;
    let mut chars = value.strip_prefix('"')?.chars();
    let mut exe = String::new();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Some(exe),
            '\\' => exe.push(chars.next()?),
            '%' => {
                if chars.next()? != '%' {
                    return None;
                }
                exe.push('%');
            }
            other => exe.push(other),
        }
    }
    None
}

fn property<'a>(output: &'a str, key: &str) -> Option<&'a str> {
    output
        .lines()
        .find_map(|line| line.strip_prefix(key)?.strip_prefix('='))
}

fn xml_element<'a>(xml: &'a str, name: &str) -> Option<&'a str> {
    // The opening tag may carry attributes (`<Actions Context="Author">`); `<Actions/>` is empty.
    let open = format!("<{name}");
    let close = format!("</{name}>");
    let mut from = 0;
    let tag_end = loop {
        let at = xml[from..].find(&open)? + from;
        let after = xml[at + open.len()..].chars().next()?;
        if after == '>' || after.is_whitespace() {
            break xml[at..].find('>')? + at;
        }
        from = at + open.len();
    };
    if xml[..tag_end].ends_with('/') {
        return None;
    }
    let start = tag_end + 1;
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
            "/Users/a/x ; y/cfg",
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
    fn launchd_print_with_extra_or_reordered_arguments_is_not_ours() {
        for args in [
            vec![
                "/bin/evil",
                "-c",
                "run",
                "/bin/zeroclaw",
                "--config-dir",
                "/Users/a b/.local-agent",
                "service",
                "run-launchd-daemon",
            ],
            vec![
                "/bin/zeroclaw",
                "--config-dir",
                "/Users/a b/.local-agent",
                "service",
                "run-launchd-daemon",
                "--extra",
            ],
            vec![
                "bin/zeroclaw",
                "--config-dir",
                "/Users/a b/.local-agent",
                "service",
                "run-launchd-daemon",
            ],
        ] {
            let out = launchd_print(&args);
            assert!(
                matches!(
                    classify_launchd_print(true, &out, &identity()),
                    Ownership::Foreign(_)
                ),
                "{args:?}"
            );
        }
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

    const UNIT_FILE: &str = "/h/.config/systemd/user/u.service";

    fn systemd_show(load: &str, drop_ins: &str, argv: &str) -> String {
        format!(
            "LoadState={load}\nFragmentPath={UNIT_FILE}\nDropInPaths={drop_ins}\nExecStart={{ path=/bin/zeroclaw ; argv[]={argv} ; ignore_errors=no ; start_time=[n/a] }}\nExecStartPre=\nExecStartPost=\nExecStop=\nExecStopPost=\nExecReload=\n"
        )
    }

    #[test]
    fn systemd_show_classification() {
        let id = identity();
        let unit = Path::new(UNIT_FILE);
        let ours_argv = "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon";
        let ours = systemd_show("loaded", "", ours_argv);
        assert_eq!(
            classify_systemd_show(true, &ours, &id, unit),
            Ownership::Ours
        );

        let foreign = systemd_show("loaded", "", "/bin/zeroclaw daemon");
        assert!(matches!(
            classify_systemd_show(true, &foreign, &id, unit),
            Ownership::Foreign(_)
        ));

        let drop_in = systemd_show(
            "loaded",
            "/h/.config/systemd/user/u.service.d/o.conf",
            ours_argv,
        );
        assert!(matches!(
            classify_systemd_show(true, &drop_in, &id, unit),
            Ownership::Unverifiable(_)
        ));

        assert_eq!(
            classify_systemd_show(true, "LoadState=not-found\n", &id, unit),
            Ownership::Absent
        );
        assert!(matches!(
            classify_systemd_show(false, "Failed to connect to bus\n", &id, unit),
            Ownership::Unverifiable(_)
        ));
        assert!(matches!(
            classify_systemd_show(true, "LoadState=masked\n", &id, unit),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn systemd_show_must_come_from_the_verified_file_with_exactly_one_command() {
        let id = identity();
        let unit = Path::new(UNIT_FILE);
        let argv = "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon";
        // Loaded from another file than the one verified on disk.
        let other_file =
            systemd_show("loaded", "", argv).replace(UNIT_FILE, "/etc/systemd/user/u.service");
        assert!(matches!(
            classify_systemd_show(true, &other_file, &id, unit),
            Ownership::Foreign(_)
        ));
        // A property that is missing is never read as empty.
        let no_drop_ins = systemd_show("loaded", "", argv).replace("DropInPaths=\n", "");
        assert!(matches!(
            classify_systemd_show(true, &no_drop_ins, &id, unit),
            Ownership::Unverifiable(_)
        ));
        let no_fragment =
            systemd_show("loaded", "", argv).replace(&format!("FragmentPath={UNIT_FILE}\n"), "");
        assert!(matches!(
            classify_systemd_show(true, &no_fragment, &id, unit),
            Ownership::Unverifiable(_)
        ));
        // A second command in the same ExecStart property.
        let two = systemd_show("loaded", "", argv).replace(
            "ignore_errors=no ; start_time=[n/a] }",
            "ignore_errors=no ; start_time=[n/a] }{ path=/bin/evil ; argv[]=/bin/evil ; ignore_errors=no }",
        );
        assert!(matches!(
            classify_systemd_show(true, &two, &id, unit),
            Ownership::Foreign(_)
        ));
        // A different executable that merely ends with our arguments.
        let swapped = systemd_show(
            "loaded",
            "",
            &format!("/bin/evil --config-dir /Users/a b/.local-agent daemon"),
        );
        assert!(matches!(
            classify_systemd_show(true, &swapped, &id, unit),
            Ownership::Foreign(_)
        ));
    }

    #[test]
    fn a_hook_free_unit_whose_show_output_omits_the_empty_hook_lines_is_ours() {
        let id = identity();
        let unit = Path::new(UNIT_FILE);
        let argv = "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon";
        let mut show = systemd_show("loaded", "", argv);
        for hook in [
            "ExecStartPre",
            "ExecStartPost",
            "ExecStop",
            "ExecStopPost",
            "ExecReload",
        ] {
            show = show.replace(&format!("{hook}=\n"), "");
        }
        assert_eq!(
            classify_systemd_show(true, &show, &id, unit),
            Ownership::Ours
        );
    }

    #[test]
    fn a_loaded_unit_with_cached_exec_hooks_is_not_ours_but_an_omitted_hook_line_is_empty() {
        let id = identity();
        let unit = Path::new(UNIT_FILE);
        let argv = "/bin/zeroclaw --config-dir /Users/a b/.local-agent daemon";
        for hook in [
            "ExecStartPre",
            "ExecStartPost",
            "ExecStop",
            "ExecStopPost",
            "ExecReload",
        ] {
            let with_hook = systemd_show("loaded", "", argv).replace(
                &format!("{hook}=\n"),
                &format!("{hook}={{ path=/bin/x ; argv[]=/bin/x }}\n"),
            );
            assert!(
                matches!(
                    classify_systemd_show(true, &with_hook, &id, unit),
                    Ownership::Foreign(_)
                ),
                "{hook}"
            );
            let missing = systemd_show("loaded", "", argv).replace(&format!("{hook}=\n"), "");
            assert!(
                matches!(
                    classify_systemd_show(true, &missing, &id, unit),
                    Ownership::Ours
                ),
                "{hook}: systemd omits empty hook lines, so a missing line means empty"
            );
        }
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
        // schtasks may emit attributes on the collection element.
        let with_context = ours.replace("<Actions>", "<Actions Context=\"Author\">");
        assert_eq!(
            classify_schtasks_xml(true, &with_context, &id),
            Ownership::Ours
        );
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

        let unit = super::super::render_systemd_unit(Path::new("/bin/zeroclaw"), &id);
        assert_eq!(classify_unit_file_text(&unit, &id), Ownership::Ours);
        assert!(matches!(
            classify_unit_file_text("[Service]\nExecStart=/bin/zeroclaw daemon\n", &id),
            Ownership::Unverifiable(_)
        ));
        assert!(matches!(
            classify_unit_file_text("[Unit]\n", &id),
            Ownership::Unverifiable(_)
        ));
    }

    #[test]
    fn a_plist_is_ours_only_when_byte_identical_to_what_this_build_writes() {
        let id = identity();
        let plist = super::super::render_macos_launch_agent_plist(
            Path::new("/bin/zeroclaw"),
            Path::new(id.canonical_dir()),
            &id.launchd_label(),
        );
        // A comment that repeats our label and argument block, ahead of a foreign label.
        let forged = plist.replacen(
            &format!("<string>{}</string>", id.launchd_label()),
            &format!(
                "<string>{LEGACY_LAUNCHD_LABEL}</string>\n  <!-- {} -->",
                plist
                    .lines()
                    .filter(|l| l.contains(&id.launchd_label()) || l.contains("--config-dir"))
                    .collect::<String>()
            ),
            1,
        );
        assert!(matches!(
            classify_plist_text(&forged, &id),
            Ownership::Foreign(_)
        ));
        // Extra keys and extra program arguments are additions this build never writes.
        for edited in [
            plist.replace(
                "</dict>\n</plist>",
                "  <key>Disabled</key>\n  <false/>\n</dict>\n</plist>",
            ),
            plist.replace(
                "<string>run-launchd-daemon</string>",
                "<string>run-launchd-daemon</string>\n    <string>--extra</string>",
            ),
            format!("{plist}<!-- trailing -->\n"),
        ] {
            assert!(
                matches!(classify_plist_text(&edited, &id), Ownership::Foreign(_)),
                "{edited}"
            );
        }
        // An XML-escaped executable still round-trips.
        let tricky = super::super::render_macos_launch_agent_plist(
            Path::new("/tmp/a&b<c>/zeroclaw"),
            Path::new(id.canonical_dir()),
            &id.launchd_label(),
        );
        assert_eq!(classify_plist_text(&tricky, &id), Ownership::Ours);
    }

    #[test]
    fn a_unit_is_ours_only_when_byte_identical_to_what_this_build_writes() {
        let id = identity();
        let unit = super::super::render_systemd_unit(Path::new("/bin/zeroclaw"), &id);
        for edited in [
            // A second ExecStart, a reset followed by a foreign one, extra Exec* and an alias.
            unit.replace(
                "Restart=always",
                "ExecStart=\"/bin/evil\" run\nRestart=always",
            ),
            unit.replace(
                "Restart=always",
                "ExecStart=\nExecStart=/bin/evil\nRestart=always",
            ),
            unit.replace("Restart=always", "ExecStartPre=/bin/evil\nRestart=always"),
            unit.replace(
                "WantedBy=default.target",
                "WantedBy=default.target\nAlias=zeroclaw.service",
            ),
            // Same ExecStart suffix, different executable text appended after the config dir.
            unit.replace(" daemon\n", " daemon --extra\n"),
        ] {
            assert!(
                matches!(classify_unit_file_text(&edited, &id), Ownership::Foreign(_)),
                "{edited}"
            );
        }
        // An executable with quote, backslash and percent characters round-trips.
        let tricky =
            super::super::render_systemd_unit(Path::new("/opt/a \"b\"\\c%d/zeroclaw"), &id);
        assert_eq!(classify_unit_file_text(&tricky, &id), Ownership::Ours);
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
