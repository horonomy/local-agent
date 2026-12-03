//! HORO-2381: the local-agent-minimal binary must refuse every listener,
//! service and channel-receive command before touching config or opening a socket.
#![cfg(feature = "local-agent-minimal")]

use std::process::Command;

fn run_zeroclaw(config_dir: &std::path::Path, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_zeroclaw"))
        .arg("--config-dir")
        .arg(config_dir)
        .args(args)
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
        (vec!["service", "install"], "service"),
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

#[test]
fn default_config_is_not_refused_as_hostile() {
    let output = run_with_config("", &["cron", "list"]);
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        output.status.success() && !stderr.contains("does not provide"),
        "a clean config must pass the hostile-config gate; got: {stderr}"
    );
}

/// Service-manager unit names are host-global, so no `service` subcommand may reach the
/// service manager from this profile (an earlier QA run stopped another product's unit).
#[test]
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
    ] {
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

#[test]
fn status_does_not_report_a_host_service() {
    let output = run_with_config("", &["status"]);
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(output.status.success(), "status must still run");
    assert!(
        !stdout.contains("Service:"),
        "minimal status must not report a host service state; got: {stdout}"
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
    for name in ["daemon", "gateway", "service", "relay", "desktop"] {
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
