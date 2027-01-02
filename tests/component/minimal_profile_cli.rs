//! HORO-2381: the local-agent-minimal binary must refuse every listener,
//! service and channel-receive command before touching config or opening a socket.
#![cfg(feature = "local-agent-minimal")]

use std::process::Command;
use zeroclaw::{MINIMAL_REFUSED_COMMANDS, RefusedCommand};

fn refused() -> impl Iterator<Item = &'static RefusedCommand> {
    MINIMAL_REFUSED_COMMANDS.iter()
}

fn surface(entry: &RefusedCommand) -> String {
    entry.path.join(" ")
}

/// Whether `text` shows `zeroclaw <surface>` as a whole command (not a longer name like
/// `zeroclaw service-x`).
fn shows_command(text: &str, surface: &str) -> bool {
    let needle = format!("zeroclaw {surface}");
    text.match_indices(&needle).any(|(at, _)| {
        text[at + needle.len()..]
            .chars()
            .next()
            .is_none_or(|next| !(next.is_alphanumeric() || next == '-'))
    })
}

fn run_zeroclaw(config_dir: &std::path::Path, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_zeroclaw"))
        .arg("--config-dir")
        .arg(config_dir)
        .args(args)
        // A regression must never reach this host's launchctl/systemctl: the child gets
        // no inherited environment and an unresolvable PATH, so no service manager exists.
        .env_clear()
        .env("PATH", "/nonexistent-local-agent-test-path")
        .env("HOME", config_dir)
        .env("LC_ALL", "C")
        .output()
        .expect("spawn zeroclaw")
}

fn run_with_config(config_toml: &str, args: &[&str]) -> std::process::Output {
    let config_dir = tempfile::tempdir().unwrap();
    std::fs::write(config_dir.path().join("config.toml"), config_toml).unwrap();
    run_zeroclaw(config_dir.path(), args)
}

#[test]
fn ingress_commands_are_refused_before_any_setup() {
    for (args, surface) in [
        (vec!["daemon"], "daemon"),
        (vec!["gateway"], "gateway"),
        (vec!["desktop"], "desktop"),
        (vec!["desktop", "--install"], "desktop"),
        (vec!["acp"], "acp"),
        (vec!["locales", "fetch", "ja"], "locales"),
        (vec!["channel", "start"], "channel start"),
        (
            vec![
                "relay",
                "claim",
                "synthetic-token",
                "--control",
                "https://control.invalid",
            ],
            "relay",
        ),
    ] {
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), &args);
        assert!(
            !output.status.success(),
            "`zeroclaw {}` must be refused",
            args.join(" ")
        );
        assert!(
            std::fs::read_dir(config_dir.path())
                .unwrap()
                .next()
                .is_none(),
            "a refused command must not create config or state under the config dir"
        );
        let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(
            stderr.contains(&format!(
                "`zeroclaw {surface}` is not available in the local-agent-minimal profile"
            )),
            "refusal for `{surface}` must name the profile; got: {stderr}"
        );
        assert!(
            !stderr.contains("curl -fsSL") && !stderr.contains("zeroclaw-labs"),
            "refusal for `{surface}` must not point at the upstream installer; got: {stderr}"
        );
        assert!(
            stderr.contains("cargo build --release"),
            "refusal for `{surface}` must say how to get the build that includes it; got: {stderr}"
        );
        assert!(
            !stderr.contains("lists the builds that include it"),
            "refusal for `{surface}` must not claim releases publish a build with it; got: {stderr}"
        );
    }
}

#[test]
fn update_is_refused_offline_before_any_setup() {
    for args in [
        vec!["update"],
        vec!["update", "--check"],
        vec!["update", "--standard"],
    ] {
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), &args);
        assert!(
            !output.status.success(),
            "`zeroclaw {}` must be refused",
            args.join(" ")
        );
        assert!(
            std::fs::read_dir(config_dir.path())
                .unwrap()
                .next()
                .is_none(),
            "a refused update must not create config or state under the config dir"
        );
        let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(
            stderr
                .contains("`zeroclaw update` is not available in the local-agent-minimal profile"),
            "refusal must name the profile; got: {stderr}"
        );
        assert!(
            !stderr.contains("api.github.com") && !stderr.contains("zeroclaw-labs"),
            "refusal must not point at the upstream release API; got: {stderr}"
        );
    }
}

#[test]
fn hostile_config_enabling_remote_surfaces_is_refused() {
    for (toml, needle) in [
        ("[wss]\nenabled = true\n", "[wss] enabled"),
        ("[relay]\nenabled = true\n", "[relay] enabled"),
        ("[enroll]\nenabled = true\n", "[enroll] enabled"),
        ("[a2a.server]\nenabled = true\n", "[a2a.server] enabled"),
        (
            "[tunnel]\ntunnel_provider = \"tailscale\"\n",
            "[tunnel] provider tailscale",
        ),
        (
            "[channels.telegram.default]\nbot_token = \"synthetic-test-token\"\n",
            "[channels.telegram] configured",
        ),
    ] {
        let output = run_with_config(toml, &["cron", "list"]);
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(!output.status.success(), "`{needle}` must be refused");
        assert!(
            stderr.contains(needle) && stderr.contains("local-agent-minimal"),
            "refusal must name `{needle}` and the profile; got: {stderr}"
        );
    }
}

#[test]
fn hostile_config_does_not_block_repair_commands() {
    let output = run_with_config("[wss]\nenabled = true\n", &["status"]);
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        !stderr.contains("local-agent-minimal profile does not provide"),
        "repair commands must stay reachable; got: {stderr}"
    );
}

/// HORO-2415 QA-001: the profile provides no channel runtime, so creating a channel alias must
/// be refused before the config file is touched, not written and then refused on the next run.
#[test]
fn channels_create_is_refused_without_changing_the_config() {
    for channel_type in ["telegram", "discord", "slack"] {
        let config_dir = tempfile::tempdir().unwrap();
        let config_path = config_dir.path().join("config.toml");
        std::fs::write(&config_path, "").unwrap();
        let before = std::fs::read(&config_path).unwrap();

        let output = run_zeroclaw(
            config_dir.path(),
            &["channels", "create", channel_type, "qa"],
        );
        let stderr = String::from_utf8_lossy(&output.stderr);

        assert!(
            !output.status.success(),
            "`channels create {channel_type}` must be refused; got: {stderr}"
        );
        assert!(
            stderr.contains("local-agent-minimal") && stderr.contains("nothing was written"),
            "refusal for {channel_type} must name the profile and say nothing was written; got: {stderr}"
        );
        assert_eq!(
            std::fs::read(&config_path).unwrap(),
            before,
            "{channel_type}: the config file must be byte-identical after a refused create"
        );
        let follow_up = run_zeroclaw(config_dir.path(), &["agents", "list"]);
        assert!(
            follow_up.status.success(),
            "{channel_type}: the config must stay usable; got: {}",
            String::from_utf8_lossy(&follow_up.stderr)
        );
    }
}

/// HORO-2415 QA-001-REOPEN: `config set` and `config init` can also create a channel alias
/// (the alias is made implicitly), so they must refuse before writing, like `channels create`.
#[test]
fn config_writers_refuse_an_unsupported_channel_without_changing_the_config() {
    let attempts: [&[&str]; 3] = [
        &["config", "set", "channels.telegram.qa.api_base_url", "x"],
        &[
            "config",
            "set",
            "--no-interactive",
            "channels.discord.qa.enabled",
            "false",
        ],
        &["config", "init", "channels.slack.qa"],
    ];
    for args in attempts {
        let config_dir = tempfile::tempdir().unwrap();
        let config_path = config_dir.path().join("config.toml");
        std::fs::write(&config_path, "schema_version = 3\n").unwrap();
        let before = std::fs::read(&config_path).unwrap();

        let output = run_zeroclaw(config_dir.path(), args);
        let stderr = String::from_utf8_lossy(&output.stderr);

        assert!(
            !output.status.success(),
            "{args:?} must be refused; got: {stderr}"
        );
        assert!(
            stderr.contains("local-agent-minimal") && stderr.contains("nothing was written"),
            "{args:?}: refusal must name the profile and say nothing was written; got: {stderr}"
        );
        assert_eq!(
            std::fs::read(&config_path).unwrap(),
            before,
            "{args:?}: the config file must be byte-identical after a refused write"
        );
        let follow_up = run_zeroclaw(config_dir.path(), &["agents", "list"]);
        assert!(
            follow_up.status.success(),
            "{args:?}: the config must stay usable; got: {}",
            String::from_utf8_lossy(&follow_up.stderr)
        );
    }
}

/// The new-surface check must not block an ordinary supported setting.
#[test]
fn config_set_of_a_supported_setting_still_works() {
    let config_dir = tempfile::tempdir().unwrap();
    std::fs::write(
        config_dir.path().join("config.toml"),
        "schema_version = 3\n",
    )
    .unwrap();
    let output = run_zeroclaw(
        config_dir.path(),
        &["config", "set", "--no-interactive", "wss.enabled", "false"],
    );
    assert!(
        output.status.success(),
        "a supported setting must still be writable; got: {}",
        String::from_utf8_lossy(&output.stderr)
    );
}

/// A config that already carries an unsupported channel (written by an older build, or by hand)
/// must be fixable from the CLI, and the refusal must name a command that works.
#[test]
fn an_unsupported_channel_in_the_config_can_be_deleted_from_the_cli() {
    let config_dir = tempfile::tempdir().unwrap();
    std::fs::write(
        config_dir.path().join("config.toml"),
        // The shape the previous `channels create telegram qa` wrote.
        "schema_version = 3\n\n[channels]\n\n[channels.telegram]\n\n[channels.telegram.qa]\n\
         api_base_url = \"https://api.telegram.org\"\nenabled = false\n",
    )
    .unwrap();

    let blocked = run_zeroclaw(config_dir.path(), &["agents", "list"]);
    let blocked_stderr = String::from_utf8_lossy(&blocked.stderr);
    assert!(
        !blocked.status.success(),
        "the guard must still refuse other commands"
    );
    assert!(
        blocked_stderr.contains("zeroclaw channels delete <type> <alias> --yes"),
        "the refusal must name a command that removes the channel; got: {blocked_stderr}"
    );

    let delete = run_zeroclaw(
        config_dir.path(),
        &["channels", "delete", "telegram", "qa", "--yes"],
    );
    assert!(
        delete.status.success(),
        "`channels delete` must work on a config the guard would refuse; got: {}",
        String::from_utf8_lossy(&delete.stderr)
    );

    let recovered = run_zeroclaw(config_dir.path(), &["agents", "list"]);
    assert!(
        recovered.status.success(),
        "agents list must work after the channel is deleted; got: {}",
        String::from_utf8_lossy(&recovered.stderr)
    );
}

#[test]
fn default_config_is_not_refused_as_hostile() {
    let output = run_with_config("", &["cron", "list"]);
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        output.status.success() && !stderr.contains("does not provide"),
        "a clean config must pass the hostile-config gate; got: {stderr}"
    );
}

/// Whether this test process could write a system path a regressed OpenRC command would touch.
/// Privilege alone is not the test: the service account owns its own log directory.
#[cfg(unix)]
fn can_write_host_service_paths() -> bool {
    [
        "/etc/init.d",
        "/var/log/zeroclaw",
        "/var/log/zeroclaw/access.log",
        "/var/log",
    ]
    .iter()
    .any(|path| {
        Command::new("test")
            .args(["-w", path])
            .status()
            .map(|status| status.success())
            .unwrap_or(true)
    })
}

/// Service-manager unit names are host-global, so no `service` subcommand may reach the
/// service manager from this profile (an earlier QA run stopped another product's unit).
// Unix only: on Windows an executable lookup still reaches the system directory, so a regression
// here could run the real `schtasks`. Windows coverage of this refusal is NOT_VERIFIED.
#[test]
#[cfg(unix)]
fn every_service_subcommand_is_refused_before_any_service_manager_call() {
    for sub in [
        vec!["install"],
        vec!["start"],
        vec!["stop"],
        vec!["restart"],
        vec!["status"],
        vec!["uninstall"],
        vec!["logs"],
        vec!["run-launchd-daemon"],
        vec!["run-windows-daemon"],
        vec!["run-desktop-daemon", "--port", "1"],
        vec!["run-openrc-log-writer", "stdout"],
    ] {
        // These two reach /etc/init.d and /var/log on a regressed OpenRC path, which a fake
        // PATH does not intercept; refuse to run them where that write could succeed.
        if can_write_host_service_paths() && matches!(sub[0], "uninstall" | "run-openrc-log-writer")
        {
            continue;
        }
        let config_dir = tempfile::tempdir().unwrap();
        let mut args = vec!["service"];
        args.extend(sub.iter().copied());
        let output = run_zeroclaw(config_dir.path(), &args);
        let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(
            !output.status.success(),
            "`zeroclaw {}` must be refused",
            args.join(" ")
        );
        assert!(
            stderr
                .contains("`zeroclaw service` is not available in the local-agent-minimal profile"),
            "`zeroclaw {}` must be refused by the profile, not run; got: {stderr}",
            args.join(" ")
        );
        assert!(
            std::fs::read_dir(config_dir.path())
                .unwrap()
                .next()
                .is_none(),
            "a refused service command must not create config or state"
        );
    }
}

// Unix only: on Windows the system directory is searched even with an unresolvable PATH, so a
// regression could reach the real Task Scheduler.
#[cfg(unix)]
#[test]
fn status_does_not_report_a_host_service() {
    let output = run_with_config("", &["status"]);
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(output.status.success(), "status must still run");
    let service_lines: Vec<&str> = stdout.lines().filter(|l| l.contains("Service:")).collect();
    assert_eq!(
        service_lines.len(),
        1,
        "minimal status must have exactly one service line; got: {stdout}"
    );
    assert!(
        service_lines[0]
            .contains("none (the local-agent-minimal profile has no background service)"),
        "minimal status must say it has no service; got: {}",
        service_lines[0]
    );
}

#[test]
fn doctor_reports_only_diagnostics_the_profile_has() {
    let output = run_with_config("", &["doctor"]);
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        !stdout.contains("[daemon]") && !stdout.contains("gateway port"),
        "minimal doctor must not report a daemon or gateway it does not have; got: {stdout}"
    );
    assert!(
        stdout.contains("[workspace]"),
        "minimal doctor must still check the workspace; got: {stdout}"
    );
}

#[test]
fn help_marks_unavailable_commands_and_refuses_their_own_help() {
    let config_dir = tempfile::tempdir().unwrap();
    let help = run_zeroclaw(config_dir.path(), &["--help"]);
    let stdout = String::from_utf8_lossy(&help.stdout);
    assert!(help.status.success(), "top-level help must work");
    for name in refused().filter(|e| e.path.len() == 1).map(|e| e.path[0]) {
        let line = stdout
            .lines()
            .find(|l| l.trim_start().starts_with(name))
            .unwrap_or_else(|| panic!("`{name}` missing from help: {stdout}"));
        assert!(
            line.contains("unavailable in the local-agent-minimal profile"),
            "help must mark `{name}` unavailable; got: {line}"
        );
    }

    for args in [
        vec!["service", "--help"],
        vec!["relay", "-h"],
        vec!["locales", "help"],
        vec!["help", "service"],
        vec!["--log-level", "debug", "service", "--help"],
    ] {
        let output = run_zeroclaw(config_dir.path(), &args);
        assert!(!output.status.success(), "{args:?} must be refused");
        let text = String::from_utf8_lossy(&output.stdout).into_owned()
            + &String::from_utf8_lossy(&output.stderr);
        assert!(
            text.contains("is not available in the local-agent-minimal profile")
                && !text.contains("Usage:"),
            "{args:?} must refuse instead of printing upstream usage; got: {text}"
        );
    }
}

/// No refused service command may reach a service manager. Fake managers that record
/// a marker are the only executables on PATH, so a call would be seen, not run.
#[test]
#[cfg(unix)]
fn refused_service_commands_never_invoke_a_service_manager() {
    use std::os::unix::fs::PermissionsExt;
    let fakes = tempfile::tempdir().unwrap();
    let markers = tempfile::tempdir().unwrap();
    let home = tempfile::tempdir().unwrap();
    for tool in [
        "launchctl",
        "systemctl",
        "rc-service",
        "journalctl",
        "schtasks",
        "loginctl",
    ] {
        let path = fakes.path().join(tool);
        std::fs::write(
            &path,
            format!(
                "#!/bin/sh\necho \"$@\" >> '{}'/{tool}\n",
                markers.path().display()
            ),
        )
        .unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
    }
    // Positive control: the fakes record a call made through this PATH, so an empty marker
    // directory below proves no call happened rather than that recording is broken.
    let control = Command::new("launchctl")
        .env_clear()
        .env("PATH", fakes.path())
        .arg("control")
        .status()
        .expect("fake launchctl runs");
    assert!(control.success());
    assert!(
        markers.path().join("launchctl").exists(),
        "fake service managers must record the calls made to them"
    );
    std::fs::remove_file(markers.path().join("launchctl")).unwrap();
    let refused: [&[&str]; 7] = [
        &["service", "stop"],
        &["service", "uninstall"],
        &["service", "status"],
        &["service", "restart"],
        &["service", "start"],
        &["service", "install"],
        &["channel", "bind-telegram", "someone"],
    ];
    for args in refused {
        if can_write_host_service_paths() && args == ["service", "uninstall"] {
            continue;
        }
        let config_dir = tempfile::tempdir().unwrap();
        let output = Command::new(env!("CARGO_BIN_EXE_zeroclaw"))
            .arg("--config-dir")
            .arg(config_dir.path())
            .args(args)
            .env_clear()
            .env("PATH", fakes.path())
            .env("HOME", home.path())
            .env("LC_ALL", "C")
            .output()
            .expect("spawn zeroclaw");
        let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(
            !output.status.success()
                && stderr.contains("is not available in the local-agent-minimal profile"),
            "`{}` must be refused by the profile; got: {stderr}",
            args.join(" ")
        );
    }
    // Commands that stay available must not reach a service manager either.
    for args in [&["status"][..], &["doctor"][..]] {
        let config_dir = tempfile::tempdir().unwrap();
        let ran = Command::new(env!("CARGO_BIN_EXE_zeroclaw"))
            .arg("--config-dir")
            .arg(config_dir.path())
            .args(args)
            .env_clear()
            .env("PATH", fakes.path())
            .env("HOME", home.path())
            .env("LC_ALL", "C")
            .output()
            .expect("spawn zeroclaw");
        assert!(
            ran.status.code().is_some(),
            "`zeroclaw {}` must run to completion, not be killed",
            args.join(" ")
        );
    }
    assert!(
        std::fs::read_dir(markers.path()).unwrap().next().is_none(),
        "a refused service command reached a service manager"
    );
}

#[test]
fn channel_help_does_not_offer_bind_telegram() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["channel", "--help"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(output.status.success(), "channel help must work: {text}");
    assert!(
        !text.contains("bind-telegram"),
        "bind-telegram restarts a host service and must not be offered; got: {text}"
    );
    assert!(
        !text.contains("Start all configured channels"),
        "channel start is refused in this profile and must not be listed; got: {text}"
    );
}

/// A fresh config directory that is never removed, so a verification run keeps what it produced.
fn retained_config_dir(label: &str) -> std::path::PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::path::Path::new(env!("CARGO_TARGET_TMPDIR"))
        .join(format!("{label}-{}-{nanos}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// Cron delivery needs a channel, and this profile has none: the delivery options stay accepted
/// (the runtime still validates them) but their help must not offer channel types as destinations.
#[test]
fn cron_help_does_not_advertise_unsupported_delivery_channels() {
    let config_dir = retained_config_dir("cron-delivery-help");
    for sub in ["add", "add-at", "add-every", "once", "update"] {
        let output = run_zeroclaw(&config_dir, &["cron", sub, "--help"]);
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        assert!(output.status.success(), "cron {sub} help must work: {text}");
        let lowered = text.to_lowercase();
        for channel in ["telegram", "discord", "slack"] {
            assert!(
                !lowered.contains(channel),
                "cron {sub} help advertises {channel}, which this profile cannot deliver to; got: {text}"
            );
        }
        for flag in ["--channel", "--to", "--thread"] {
            assert!(
                text.contains(flag),
                "cron {sub} help must still list {flag}; got: {text}"
            );
        }
        assert!(
            text.contains("unavailable in the local-agent-minimal profile"),
            "cron {sub} help must say delivery is unavailable; got: {text}"
        );
    }
}

/// `--help` prose must describe this profile: no `config schema`, no daemon/scheduler/channel
/// freshness in `doctor`, and no public tunnel offered by `onboard`. The replacement wording is
/// localized through the CLI catalogue, so every bundled locale is checked, not only English.
#[test]
fn help_prose_does_not_describe_surfaces_the_profile_lacks() {
    // (locale, doctor note, onboard tunnel note, onboard channels note) as shipped in that locale's cli.ftl.
    let locales = [
        (
            "en",
            "unavailable in the local-agent-minimal profile",
            "Public-internet tunnels are not offered",
            "no chat platform can be configured",
        ),
        (
            "es",
            "no están disponibles en el perfil local-agent-minimal",
            "No se ofrecen túneles a Internet público",
            "ninguna plataforma de chat se puede configurar",
        ),
        (
            "fr",
            "ne sont pas disponibles dans le profil local-agent-minimal",
            "Les tunnels vers Internet public ne sont pas proposés",
            "aucune plateforme de chat ne peut être configurée",
        ),
        (
            "ja",
            "local-agent-minimal プロファイルでは利用できません",
            "公開インターネットへのトンネルは提供されません",
            "チャットプラットフォームは設定できません",
        ),
        (
            "zh-CN",
            "在 local-agent-minimal 配置档中不可用",
            "不提供公共互联网隧道",
            "无法配置聊天平台",
        ),
    ];
    for (locale, doctor_note, tunnel_note, channels_note) in locales {
        let config_dir = retained_config_dir(&format!("help-prose-{locale}"));
        std::fs::write(
            config_dir.join("config.toml"),
            format!("locale = \"{locale}\"\n"),
        )
        .unwrap();
        let help = |args: &[&str]| {
            let output = run_zeroclaw(&config_dir, args);
            let text = String::from_utf8_lossy(&output.stdout).into_owned();
            assert!(
                output.status.success(),
                "[{locale}] {args:?} help must work: {text}"
            );
            text
        };

        let config = help(&["config", "--help"]);
        for pointer in ["'schema'", "\u{300c}schema\u{300d}"] {
            assert!(
                !config.contains(pointer),
                "[{locale}] config help points at the refused schema command; got: {config}"
            );
        }

        let doctor = help(&["doctor", "--help"]);
        assert!(
            doctor.contains(doctor_note),
            "[{locale}] doctor help must carry the localized unavailable note; got: {doctor}"
        );
        assert!(
            !doctor.contains("daemon/scheduler/channel freshness"),
            "[{locale}] doctor help advertises upstream diagnostics; got: {doctor}"
        );
        if locale != "en" {
            assert!(
                !doctor.contains("Daemon, scheduler and channel freshness"),
                "[{locale}] doctor help fell back to English; got: {doctor}"
            );
        }

        let onboard = help(&["onboard", "--help"]);
        assert!(
            onboard.contains(tunnel_note),
            "[{locale}] onboard help must carry the localized tunnel note; got: {onboard}"
        );
        assert!(
            onboard.contains(channels_note),
            "[{locale}] onboard help must carry the localized channels note; got: {onboard}"
        );
        assert!(
            !onboard.contains("Pick which chat platforms"),
            "[{locale}] onboard help advertises chat platforms this profile lacks; got: {onboard}"
        );
        assert!(
            !onboard.contains("expose your gateway"),
            "[{locale}] onboard help offers a public tunnel; got: {onboard}"
        );
    }
}

/// A language pack installed under `<config>/data/ftl/<locale>/` can carry an older
/// `cli-config-long-about` that words the schema pointer differently; the minimal profile must
/// still not advertise the refused `config schema` command.
#[test]
fn installed_language_pack_does_not_restore_the_schema_pointer() {
    let config_dir = retained_config_dir("help-prose-pack");
    std::fs::write(config_dir.join("config.toml"), "locale = \"fr\"\n").unwrap();
    let pack_dir = config_dir.join("data").join("ftl").join("fr");
    std::fs::create_dir_all(&pack_dir).unwrap();
    std::fs::write(
        pack_dir.join("cli.ftl"),
        "cli-config-long-about =\n    OLD-PACK-MARKER Lancez 'schema' pour tout afficher.\n",
    )
    .unwrap();
    let output = run_zeroclaw(&config_dir, &["config", "--help"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(output.status.success(), "config help must work: {text}");
    assert!(
        !text.contains("OLD-PACK-MARKER") && !text.contains("'schema'"),
        "an installed pack restored the schema pointer; got: {text}"
    );
}

/// `--help` prints a long description when one exists, and a language pack may supply
/// `<command>-long-about` with the upstream wording; the minimal-profile note must still win for
/// `doctor` and `onboard tunnel`. The `status` control proves the pack was actually loaded.
#[test]
fn installed_language_pack_long_descriptions_do_not_restore_upstream_help() {
    let config_dir = retained_config_dir("help-prose-pack-long");
    std::fs::write(config_dir.join("config.toml"), "locale = \"fr\"\n").unwrap();
    let pack_dir = config_dir.join("data").join("ftl").join("fr");
    std::fs::create_dir_all(&pack_dir).unwrap();
    std::fs::write(
        pack_dir.join("cli.ftl"),
        "cli-status-about = CONTROL-PACK-LOADED\n\
         cli-doctor-long-about =\n    LEGACY-DOCTOR-LONG daemon/scheduler/channel freshness\n\
         cli-onboard-tunnel-long-about =\n    LEGACY-TUNNEL-LONG expose your gateway\n",
    )
    .unwrap();
    let help = |args: &[&str]| {
        let output = run_zeroclaw(&config_dir, args);
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        assert!(output.status.success(), "{args:?} help must work: {text}");
        text
    };
    assert!(
        help(&["status", "--help"]).contains("CONTROL-PACK-LOADED"),
        "the language pack was not loaded, so this test proves nothing"
    );
    for args in [
        &["doctor", "--help"][..],
        &["onboard", "tunnel", "--help"][..],
    ] {
        let text = help(args);
        assert!(
            !text.contains("LEGACY-"),
            "{args:?} restored legacy pack prose; got: {text}"
        );
    }
}

/// `status --format exit-code` used to probe the configured gateway address; an answer from
/// any other process there must not read as this product being healthy.
#[test]
fn status_exit_code_never_probes_a_gateway() {
    use std::io::Read;
    use std::net::TcpListener;
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let port = listener.local_addr().unwrap().port();
    let output = run_with_config(
        &format!("[gateway]\nhost = \"127.0.0.1\"\nport = {port}\n"),
        &["status", "--format", "exit-code"],
    );
    assert!(
        !output.status.success(),
        "minimal status --format exit-code must not report success"
    );
    // Reaching the intended branch, not failing earlier in setup, is what makes the
    // no-probe check below meaningful.
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        stderr.contains("no background service or gateway to probe")
            || stdout.contains("no background service or gateway to probe"),
        "status must stop at the minimal no-gateway branch; stdout: {stdout} stderr: {stderr}"
    );
    let mut probed = false;
    if let Ok((mut conn, _)) = listener.accept() {
        let mut buf = [0u8; 1];
        probed = conn.read(&mut buf).is_ok();
    }
    assert!(
        !probed,
        "minimal status must not connect to the gateway port"
    );
}

#[test]
// Asserts the doctor report on stdout; the config loader's own startup warning for a dropped
// section goes to stderr and is a separate, shared behaviour.
fn doctor_ignores_a_malformed_daemon_only_section() {
    for (section, toml) in [
        ("rpc", "[rpc]\nmax_local_connections = \"x\"\n"),
        ("nodes", "[nodes]\nenabled = \"x\"\n"),
    ] {
        let output = run_with_config(toml, &["doctor"]);
        // The doctor report is stdout; the config loader's own stderr warning is a separate channel.
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        let config_block = text
            .split("[config]")
            .nth(1)
            .and_then(|rest| rest.split("\n  [").next())
            .unwrap_or_default();
        assert!(
            !config_block.contains(section),
            "minimal doctor must not report the daemon-only `{section}` section; got: {text}"
        );
        assert!(
            text.contains("[workspace]"),
            "minimal doctor must still run its other checks; got: {text}"
        );
    }
}

/// A malformed `[gateway]` section is dropped whole by the loader, which also resets what
/// `agents rename|delete` and `security status` read, so the minimal doctor must report it.
#[test]
fn doctor_reports_a_malformed_gateway_section() {
    let output = run_with_config("[gateway]\nport = \"x\"\n", &["doctor"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    let config_block = text
        .split("[config]")
        .nth(1)
        .and_then(|rest| rest.split("\n  [").next())
        .unwrap_or_default();
    assert!(
        config_block.contains("gateway"),
        "minimal doctor must report a malformed [gateway]; got: {text}"
    );
}

/// The commands below are refused in the minimal profile whatever the production table says.
/// The table-driven tests use `MINIMAL_REFUSED_COMMANDS` as their own inventory, so deleting an
/// entry would otherwise reopen the command and drop its test cases together.
#[test]
fn every_known_daemon_only_command_is_still_refused_independently_of_the_table() {
    let known: [&[&str]; 19] = [
        &["daemon"],
        &["oidc"],
        &["gateway"],
        &["service"],
        &["relay"],
        &["security", "issue-client-cert"],
        &["security", "revoke-client-cert"],
        &["security", "list-client-certs"],
        &["security", "enroll-paircode"],
        &["security", "relay-rotate-node-id"],
        &["sop", "pending"],
        &["sop", "logs"],
        &["sop", "approve"],
        &["sop", "deny"],
        &["config", "schema"],
        &["hardware"],
        &["peripheral", "flash"],
        &["peripheral", "flash-nucleo"],
        &["peripheral", "setup-uno-q"],
    ];
    for path in known {
        assert!(
            refused().any(|entry| entry.path == path),
            "{path:?} must stay in the refusal table"
        );
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), path);
        let text = String::from_utf8_lossy(&output.stdout).into_owned()
            + &String::from_utf8_lossy(&output.stderr);
        assert!(!output.status.success(), "{path:?} must be refused");
        assert!(
            text.contains("is not available in the local-agent-minimal profile"),
            "{path:?} must be refused with the profile message; got: {text}"
        );
    }
}

/// `oidc login` and `oidc token` obtain a token for the RPC surface this profile lacks, so both
/// are refused with their real arguments, before any config is read or any network request made.
#[test]
fn oidc_login_and_token_are_refused_with_their_arguments() {
    let cases: [&[&str]; 4] = [
        &["oidc", "login", "corp"],
        &["oidc", "login", "corp", "--browser"],
        &["oidc", "token", "corp"],
        &["oidc", "--help"],
    ];
    for args in cases {
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), args);
        let text = String::from_utf8_lossy(&output.stdout).into_owned()
            + &String::from_utf8_lossy(&output.stderr);
        assert!(!output.status.success(), "{args:?} must be refused");
        assert!(
            text.contains("is not available in the local-agent-minimal profile"),
            "{args:?} must be refused with the profile message; got: {text}"
        );
    }
}

/// Every refused command, in every way of asking for it, is refused before any setup: the
/// command itself, its help in each form, and clap's `help` subcommand before or between segments.
#[test]
fn every_refused_command_is_refused_in_every_form() {
    for entry in refused() {
        let path: Vec<&str> = entry.path.to_vec();
        let mut forms: Vec<Vec<&str>> = vec![path.clone()];
        for flag in ["--help", "-h"] {
            let mut form = path.clone();
            form.push(flag);
            forms.push(form);
        }
        let mut help_first = vec!["help"];
        help_first.extend(path.iter().copied());
        forms.push(help_first);
        if path.len() > 1 {
            let mut help_between = vec![path[0], "help"];
            help_between.extend(path[1..].iter().copied());
            forms.push(help_between);
        }
        for args in forms {
            let config_dir = tempfile::tempdir().unwrap();
            let output = run_zeroclaw(config_dir.path(), &args);
            let text = String::from_utf8_lossy(&output.stdout).into_owned()
                + &String::from_utf8_lossy(&output.stderr);
            assert!(!output.status.success(), "{args:?} must be refused");
            assert!(
                text.contains(&format!(
                    "`zeroclaw {}` is not available in the local-agent-minimal profile",
                    surface(entry)
                )) && !text.contains("Usage:"),
                "{args:?} must be refused naming `{}` without clap usage; got: {text}",
                surface(entry)
            );
            assert!(
                std::fs::read_dir(config_dir.path())
                    .unwrap()
                    .next()
                    .is_none(),
                "{args:?}: a refused command must not create config or state"
            );
        }
    }
}

#[test]
fn generated_markdown_help_omits_every_refused_command() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["markdown-help"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(output.status.success(), "markdown-help must work");
    // Positive controls: kept siblings of the refused commands stay documented.
    for kept in ["status", "channel list", "security status", "sop list"] {
        assert!(
            shows_command(&text, kept),
            "`{kept}` must stay documented; got a document without it"
        );
    }
    for entry in refused() {
        assert!(
            !shows_command(&text, &surface(entry)),
            "markdown-help must not document refused `{}`",
            surface(entry)
        );
    }
    assert!(
        !text.contains("bind-telegram") && !text.contains("HEALTHCHECK"),
        "markdown-help must not carry refused-command examples or the health-check hint"
    );
}

#[test]
fn status_help_does_not_advertise_the_refused_exit_code_probe() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["status", "--help"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(output.status.success(), "status help must work");
    assert!(
        !text.contains("HEALTHCHECK") && text.contains("unavailable"),
        "status help must say exit-code is unavailable; got: {text}"
    );
}

/// The text of fish `not __fish_seen_subcommand_from a b c` lists that belong to `parent`.
fn fish_sibling_lists(text: &str, parent: &str) -> Vec<String> {
    let marker = if parent.is_empty() {
        "__fish_zeroclaw_needs_command".to_string()
    } else {
        format!("__fish_zeroclaw_using_subcommand {parent}; and not __fish_seen_subcommand_from ")
    };
    text.lines()
        .filter(|line| line.contains(&marker))
        .map(str::to_string)
        .collect()
}

#[test]
fn shell_completions_omit_every_refused_command() {
    let config_dir = tempfile::tempdir().unwrap();
    for shell in ["bash", "zsh", "fish", "powershell", "elvish"] {
        let output = run_zeroclaw(config_dir.path(), &["completions", shell]);
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        assert!(output.status.success(), "completions {shell} must work");
        // Positive controls, written the way each shell names a kept nested command.
        let kept = match shell {
            "bash" | "zsh" => "__subcmd__sop__subcmd__list",
            "fish" => "using_subcommand sop",
            _ => "zeroclaw;sop;list",
        };
        assert!(
            text.contains(kept),
            "{shell}: kept commands stay completable"
        );
        for entry in refused() {
            let hit = |needle: &str| -> bool {
                text.match_indices(needle).any(|(at, _)| {
                    text[at + needle.len()..]
                        .chars()
                        .next()
                        .is_none_or(|next| !(next.is_alphanumeric() || next == '-'))
                })
            };
            let leaf = entry.path[entry.path.len() - 1];
            let parent = entry.path[..entry.path.len() - 1].join(" ");
            let found = match shell {
                "bash" | "zsh" => {
                    // Anchored at the root: `plugin update` also ends in `__subcmd__update`.
                    let joined = entry.path.join("__subcmd__");
                    hit(&format!("zeroclaw__subcmd__{joined}"))
                        || hit(&format!("zeroclaw__subcmd__help__subcmd__{joined}"))
                }
                "fish" => {
                    let lists = fish_sibling_lists(&text, &parent);
                    lists.iter().any(|line| {
                        line.contains(&format!("-a \"{leaf}\""))
                            || line
                                .split("__fish_seen_subcommand_from ")
                                .nth(1)
                                .is_some_and(|rest| {
                                    rest.split('"')
                                        .next()
                                        .is_some_and(|names| names.split(' ').any(|n| n == leaf))
                                })
                    }) || (entry.path.len() > 1
                        && text.contains(&format!(
                            "__fish_zeroclaw_using_subcommand {}",
                            entry.path.join(" ")
                        )))
                        || (entry.path.len() == 1
                            && text.contains(&format!("__fish_zeroclaw_using_subcommand {leaf}")))
                }
                _ => hit(&format!("zeroclaw;{}", entry.path.join(";"))),
            };
            assert!(
                !found,
                "{shell}: completions must not offer refused `{}`",
                surface(entry)
            );
        }
    }
}

/// Relay-only and WSS-only fields belong to listeners this profile lacks (and the
/// client-certificate commands that read them are refused), so a typo there stays silent in the
/// doctor report on stdout.
#[test]
fn doctor_stays_silent_about_relay_and_wss_only_fields() {
    for (section, toml) in [
        ("relay", "[relay]\ntofu = \"x\"\n"),
        ("relay", "[relay]\nrelay_insecure = \"x\"\n"),
        ("wss", "[wss]\nenabled = \"x\"\n"),
        ("wss", "[wss]\nport = \"x\"\n"),
    ] {
        let output = run_with_config(toml, &["doctor"]);
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        let config_block = text
            .split("[config]")
            .nth(1)
            .and_then(|rest| rest.split("\n  [").next())
            .unwrap_or_default();
        assert!(
            !config_block.contains(section),
            "minimal doctor must not report `{toml}`; got: {text}"
        );
        assert!(
            text.contains("[workspace]"),
            "doctor must still run: {text}"
        );
    }
}

#[test]
fn config_docs_is_refused_with_a_gateway_message_not_a_start_hint() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["config", "docs"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned()
        + &String::from_utf8_lossy(&output.stderr);
    assert!(!output.status.success());
    assert!(
        text.contains("has no gateway to serve the API explorer")
            && !text.contains("zeroclaw service start")
            && !text.contains("zeroclaw daemon"),
        "config docs must explain the missing gateway, not tell the user to start one; got: {text}"
    );
}

/// A malformed `channels` root resets fields a channel-less build still reads
/// (`show_tool_calls`, `session_backend`), so doctor reports it.
#[test]
fn doctor_reports_a_malformed_channels_root() {
    let output = run_with_config("[channels]\nshow_tool_calls = \"x\"\n", &["doctor"]);
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    let config_block = text
        .split("[config]")
        .nth(1)
        .and_then(|rest| rest.split("\n  [").next())
        .unwrap_or_default();
    assert!(
        config_block.contains("channels"),
        "minimal doctor must report the malformed channels root; got: {text}"
    );
}

/// Every command a daemon-only config section is read by must still exist in this profile.
#[test]
fn daemon_only_section_readers_are_available_commands() {
    for section in zeroclaw_config::daemon_sections::DAEMON_ONLY_SECTIONS {
        for reader in section.local_readers {
            let path: Vec<&str> = reader.split(' ').collect();
            assert!(
                !refused().any(|entry| path.len() >= entry.path.len()
                    && path[..entry.path.len()] == *entry.path),
                "`{reader}` reads `{}` but is refused in this profile",
                section.path
            );
            let config_dir = tempfile::tempdir().unwrap();
            let mut args = path.clone();
            args.push("--help");
            let output = run_zeroclaw(config_dir.path(), &args);
            assert!(
                output.status.success(),
                "`{reader}` must exist in the command tree"
            );
        }
    }
}

/// A first-time user copies the examples in `agent --help`; the parser requires an agent alias, so
/// every `zeroclaw agent` example must name one.
#[test]
fn agent_help_examples_name_an_agent() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["agent", "--help"]);
    assert!(output.status.success());
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    let examples: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|line| line.starts_with("zeroclaw agent"))
        .collect();
    assert!(
        !examples.is_empty(),
        "agent --help lists no examples: {text}"
    );
    for line in examples {
        assert!(
            line.contains(" -a ") || line.contains(" --agent "),
            "example does not name an agent, so it fails argument parsing: {line}"
        );
    }
}

/// `channel list` must not recommend `channel start`, which this profile refuses, or a
/// `config set channels...` step: a configured channel instance makes `agent` refuse to start here.
#[test]
fn channel_list_offers_no_channel_setup_steps() {
    let config_dir = tempfile::tempdir().unwrap();
    let output = run_zeroclaw(config_dir.path(), &["channel", "list"]);
    assert!(output.status.success());
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(
        text.contains("CLI"),
        "channel list must still list the built-in channel: {text}"
    );
    for forbidden in ["channel start", "config set channels"] {
        assert!(
            !text.contains(forbidden),
            "channel list offers `{forbidden}`, which this profile cannot use: {text}"
        );
    }
}

/// `channel add` and an unknown `integrations info` name used to recommend `config set channels...`;
/// a configured channel instance makes `agent` refuse to start in this profile.
#[test]
fn channel_add_and_unknown_integration_suggest_no_channel_setup() {
    for args in [
        vec!["channel", "add", "telegram", "{}"],
        vec!["integrations", "info", "no-such-integration"],
    ] {
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), &args);
        assert!(!output.status.success(), "{args:?} must fail");
        let text = String::from_utf8_lossy(&output.stdout).into_owned()
            + &String::from_utf8_lossy(&output.stderr);
        assert!(
            !text.contains("config set channels"),
            "{args:?} suggests channel setup, which this profile cannot use: {text}"
        );
        assert!(
            text.contains("local-agent-minimal") || text.contains("no channels"),
            "{args:?} must say channels are unavailable here: {text}"
        );
    }
}

/// Hardware operations are not compiled into this profile. They used to print a "requires the
/// 'hardware' feature" notice and exit 0, so a script could read a flash as having succeeded.
#[test]
fn unavailable_hardware_operations_fail_instead_of_reporting_success() {
    for args in [
        vec!["hardware", "discover"],
        vec!["peripheral", "flash"],
        vec!["peripheral", "flash-nucleo"],
        vec!["peripheral", "setup-uno-q"],
    ] {
        let config_dir = tempfile::tempdir().unwrap();
        let output = run_zeroclaw(config_dir.path(), &args);
        let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(
            !output.status.success(),
            "`zeroclaw {}` exited 0 although it did nothing: {stderr}",
            args.join(" ")
        );
        assert!(
            stderr.contains("is not available in the local-agent-minimal profile")
                && stderr.contains("`hardware` feature"),
            "`zeroclaw {}` must say why it failed: {stderr}",
            args.join(" ")
        );
        assert!(
            std::fs::read_dir(config_dir.path())
                .unwrap()
                .next()
                .is_none(),
            "`zeroclaw {}` must not create config before refusing",
            args.join(" ")
        );
    }
}

#[test]
fn closed_stdout_pipe_exits_quietly_instead_of_panicking() {
    // `zeroclaw config list | head -1` closes the read end early. The child may or may not
    // have written before the pipe closed, so either clean exit or the SIGPIPE status is fine;
    // a panic (exit 134 with a "panicked at" message) is the regression.
    let config_dir = tempfile::tempdir().unwrap();
    std::fs::write(config_dir.path().join("config.toml"), "").unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_zeroclaw"))
        .arg("--config-dir")
        .arg(config_dir.path())
        .args(["config", "list"])
        .env_clear()
        .env("PATH", "/nonexistent-local-agent-test-path")
        .env("HOME", config_dir.path())
        .env("LC_ALL", "C")
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
        .expect("spawn zeroclaw");
    drop(child.stdout.take());
    let output = child.wait_with_output().expect("wait for zeroclaw");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        !stderr.contains("panicked"),
        "broken pipe must not panic: {stderr}"
    );
    assert!(
        matches!(output.status.code(), Some(0) | Some(141)),
        "unexpected exit {:?}: {stderr}",
        output.status.code()
    );
}

#[test]
fn peripheral_help_does_not_advertise_unavailable_flashing() {
    let config_dir = tempfile::tempdir().unwrap();
    for args in [
        &["peripheral", "--help"][..],
        &["help", "peripheral"][..],
        &["markdown-help"][..],
    ] {
        let output = run_zeroclaw(config_dir.path(), args);
        assert!(output.status.success(), "{args:?} failed");
        let text = String::from_utf8_lossy(&output.stdout);
        for line in text
            .lines()
            .filter(|l| l.to_lowercase().contains("peripheral"))
        {
            assert!(
                !line.contains("peripheral flash"),
                "{args:?} advertises flashing: {line}"
            );
        }
        assert!(
            !text.contains("Add, list, flash"),
            "{args:?} still describes flashing: {text}"
        );
    }
}

#[test]
fn agent_edits_work_when_the_config_directory_path_is_too_long_for_a_daemon_socket() {
    // `<config dir>/data/daemon.sock` above the sockaddr_un limit cannot host a daemon, so the
    // offline edit must proceed instead of being refused as a failed daemon coordination.
    let base = tempfile::tempdir().unwrap();
    let deep = base.path().join("d".repeat(60)).join("e".repeat(60));
    std::fs::create_dir_all(&deep).unwrap();
    std::fs::write(deep.join("config.toml"), "").unwrap();
    let output = run_zeroclaw(&deep, &["agents", "create", "longpath"]);
    assert!(
        output.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let listed = run_zeroclaw(&deep, &["agents", "list"]);
    assert!(String::from_utf8_lossy(&listed.stdout).contains("longpath"));
}

fn stdout_of(args: &[&str]) -> String {
    let config_dir = retained_config_dir("help-stdout");
    let output = run_zeroclaw(&config_dir, args);
    assert!(
        output.status.success(),
        "`zeroclaw {}` must succeed: {}",
        args.join(" "),
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).expect("utf-8 stdout")
}

#[test]
fn channel_help_does_not_advertise_channel_types_the_profile_cannot_add() {
    for args in [
        &["channel", "--help"][..],
        &["channel", "add", "--help"][..],
    ] {
        let help = stdout_of(args).to_lowercase();
        assert!(
            help.contains("no channel runtime"),
            "`zeroclaw {}` must say the profile has no channel runtime:\n{help}",
            args.join(" ")
        );
        for channel_type in [
            "telegram", "discord", "slack", "whatsapp", "imessage", "email",
        ] {
            assert!(
                !help.contains(channel_type),
                "`zeroclaw {}` must not mention `{channel_type}`:\n{help}",
                args.join(" ")
            );
        }
    }
}

#[test]
fn generated_markdown_help_does_not_name_the_upstream_product() {
    let markdown = stdout_of(&["markdown-help"]);
    assert!(
        !markdown.contains("ZeroClaw"),
        "markdown-help must name this product, not the upstream one"
    );
    assert!(markdown.contains("Local Agent"));
}

#[cfg(not(feature = "schema-export"))]
#[test]
fn completions_do_not_offer_markdown_schema_without_schema_export() {
    for shell in ["zsh", "bash", "fish"] {
        let script = stdout_of(&["completions", shell]);
        assert!(
            !script.contains("markdown-schema"),
            "{shell} completions must not offer a command this build cannot run"
        );
    }
}

#[cfg(not(feature = "local-desktop"))]
#[test]
fn help_does_not_name_a_capture_layer_without_local_desktop() {
    let help = stdout_of(&["--help"]).to_lowercase();
    assert!(
        !help.contains("capture layer"),
        "a build without local-desktop has no capture layer:\n{help}"
    );
}

#[test]
fn help_subcommand_describes_itself() {
    for args in [&["help", "--help"][..], &["help", "-h"][..]] {
        let help = stdout_of(args);
        assert!(
            help.contains("Usage: zeroclaw help"),
            "`zeroclaw {}` must describe the help command:\n{help}",
            args.join(" ")
        );
    }
}
