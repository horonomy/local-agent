"""Tests for generate_release_docs.py and the generated files in the archive (HORO-2412)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import generate_release_docs as grd
import package_archive as pa

ROOT = Path("/build/host/checkout")


def retained_dir() -> str:
    """A fresh fixture directory that is kept after the run (never deleted by the test)."""
    return tempfile.mkdtemp(prefix="local-agent-release-docs-")


def sbom(serial: str, timestamp: str) -> str:
    return json.dumps(
        {
            "bomFormat": "CycloneDX",
            "serialNumber": serial,
            "metadata": {"timestamp": timestamp, "component": {"bom-ref": f"path+{ROOT.as_uri()}/crates/a#1"}},
            "components": [{"bom-ref": f"path+{ROOT.as_uri()}/crates/b#1", "name": f"{ROOT}/b"}],
        }
    )


class NormaliseSbom(unittest.TestCase):
    def test_runs_that_differ_only_in_serial_and_time_give_the_same_bytes(self) -> None:
        first = grd.normalise_sbom(sbom("urn:uuid:one", "2026-01-01T00:00:00Z"), ROOT)
        second = grd.normalise_sbom(sbom("urn:uuid:two", "2026-02-02T00:00:00Z"), ROOT)
        self.assertEqual(first, second)

    def test_the_build_host_path_is_removed(self) -> None:
        out = grd.normalise_sbom(sbom("urn:uuid:one", "t"), ROOT)
        self.assertNotIn("/build/host", out)

    def test_a_different_component_changes_the_serial(self) -> None:
        other = json.loads(sbom("urn:uuid:one", "t"))
        other["components"].append({"name": "extra"})
        first = json.loads(grd.normalise_sbom(sbom("urn:uuid:one", "t"), ROOT))
        second = json.loads(grd.normalise_sbom(json.dumps(other), ROOT))
        self.assertNotEqual(first["serialNumber"], second["serialNumber"])


def workspace_sbom() -> dict:
    def comp(name: str, version: str = "1") -> dict:
        return {"name": name, "version": version, "bom-ref": f"r#{name}@{version}"}

    return {
        "metadata": {
            "component": {
                "bom-ref": "root#zeroclaw@1",
                "components": [
                    {"name": "zeroclaw", "type": "application", "bom-ref": "a"},
                    {"name": "zeroclaw-acp-bridge", "type": "application", "bom-ref": "b"},
                ],
            }
        },
        "components": [comp("serde"), comp("h2"), comp("serde", "2")],
        "dependencies": [
            {"ref": "root#zeroclaw@1", "dependsOn": ["r#serde@1", "r#h2@1"]},
            {"ref": "r#h2@1", "dependsOn": ["r#serde@1"]},
        ],
    }


class FilterToProfile(unittest.TestCase):
    def test_components_outside_the_profile_and_their_edges_are_dropped(self) -> None:
        out = grd.filter_to_profile(workspace_sbom(), {("serde", "1")})
        self.assertEqual([(c["name"], c["version"]) for c in out["components"]], [("serde", "1")])
        self.assertEqual([d["ref"] for d in out["dependencies"]], ["root#zeroclaw@1"])
        self.assertEqual(out["dependencies"][0]["dependsOn"], ["r#serde@1"])

    def test_a_binary_the_archive_does_not_ship_is_dropped(self) -> None:
        out = grd.filter_to_profile(workspace_sbom(), {("serde", "1")})
        self.assertEqual([c["name"] for c in out["metadata"]["component"]["components"]], ["zeroclaw"])


class Generate(unittest.TestCase):
    def test_a_missing_tool_is_a_clear_error_and_leaves_no_scratch_files(self) -> None:
        tmp = retained_dir()
        root = Path(tmp)
        (root / "Cargo.toml").write_text("", encoding="utf-8")
        with (
            mock.patch.object(grd, "check_lockfile"),
            mock.patch.object(grd, "source_state", return_value=("c" * 40, False, b"lock")),
            mock.patch.object(grd, "profile_crates", return_value={("a", "1")}),
            mock.patch.object(grd, "_workspace_dirs", return_value=[root]),
            mock.patch.object(grd.subprocess, "run", side_effect=FileNotFoundError("cargo-cyclonedx")),
        ):
            with self.assertRaisesRegex(grd.GenerateError, "not installed"):
                grd.generate(root / "out", "aarch64-apple-darwin", root)
        self.assertEqual(sorted(p.name for p in root.iterdir() if p.name != "out"), ["Cargo.toml"])

    def test_a_leftover_scratch_file_is_refused_not_overwritten(self) -> None:
        tmp = retained_dir()
        root = Path(tmp)
        leftover = root / f"{grd.TEMP_STEM}.json"
        leftover.write_text("keep", encoding="utf-8")
        with (
            mock.patch.object(grd, "check_lockfile"),
            mock.patch.object(grd, "source_state", return_value=("c" * 40, False, b"lock")),
            mock.patch.object(grd, "profile_crates", return_value={("a", "1")}),
            mock.patch.object(grd, "_workspace_dirs", return_value=[root]),
        ):
            with self.assertRaisesRegex(grd.GenerateError, "already exists"):
                grd.generate(root / "out", "aarch64-apple-darwin", root)
        self.assertEqual(leftover.read_text(encoding="utf-8"), "keep")

    def _run_retained(
        self, root: Path, out: Path, about_fails: bool = False, states: list[tuple[str, bool, bytes]] | None = None
    ) -> dict[str, str]:
        def fake_run(argv: list[str], cwd: Path) -> None:
            if argv[1] == "cyclonedx":
                (root / f"{grd.TEMP_STEM}.json").write_text("{}", encoding="utf-8")
            else:
                Path(argv[argv.index("-o") + 1]).write_text("licences", encoding="utf-8")
                if about_fails:
                    raise grd.GenerateError("cargo about failed")

        source_patch = {"side_effect": states} if states else {"return_value": ("c" * 40, False, b"lock")}
        with (
            mock.patch.object(grd, "check_lockfile"),
            mock.patch.object(grd, "source_state", **source_patch),
            mock.patch.object(grd, "profile_crates", return_value={("a", "1")}),
            mock.patch.object(grd, "_workspace_dirs", return_value=[root]),
            mock.patch.object(grd, "_run", side_effect=fake_run),
            mock.patch.object(grd, "normalise_sbom", return_value="{}"),
            mock.patch.object(Path, "unlink", side_effect=AssertionError("retain mode must not unlink")),
            mock.patch.object(grd.os, "replace", side_effect=AssertionError("retain mode must not replace")),
            mock.patch.object(grd.os, "remove", side_effect=AssertionError("retain mode must not remove")),
        ):
            return grd.generate(out, "aarch64-apple-darwin", root, retain=True)

    def _fixture(self) -> tuple[Path, Path]:
        root = Path(retained_dir())
        return root, root / "out"

    @staticmethod
    def _run_dirs(out: Path) -> list[Path]:
        return sorted(p for p in out.iterdir() if p.name.startswith("run-"))

    def test_retain_mode_leaves_the_scratch_file_in_the_checkout_and_writes_both_documents_privately(self) -> None:
        root, out = self._fixture()
        result = self._run_retained(root, out)
        self.assertTrue((root / f"{grd.TEMP_STEM}.json").is_file())
        (run,) = self._run_dirs(out)
        self.assertEqual(result["output_dir"], str(run))
        self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")
        self.assertEqual((run / grd.SBOM_NAME).read_text(encoding="utf-8"), "{}")
        self.assertEqual(oct(run.stat().st_mode & 0o777), "0o700")

    def test_retain_mode_writes_a_manifest_the_candidate_preflight_accepts(self) -> None:
        import release_inputs as ri

        root, out = self._fixture()
        result = self._run_retained(root, out)
        run = Path(result["output_dir"])
        manifest = json.loads((run / ri.MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest["features"], ri.PROFILE_A_FEATURES)
        self.assertEqual(manifest["source_sha"], "c" * 40)
        self.assertEqual(manifest["documents"], {grd.SBOM_NAME: result[grd.SBOM_NAME], grd.LICENCES_NAME: result[grd.LICENCES_NAME]})
        binary = root / "zeroclaw"
        binary.write_bytes(b"binary")
        evidence = root / "build-evidence.json"
        evidence.write_text(
            json.dumps({
                "schema": 1, "source_sha": "c" * 40, "target": "aarch64-apple-darwin", "features": ri.PROFILE_A_FEATURES,
                "profile": "dist", "cargo_lock_sha256": ri.sha256_bytes(b"lock"), "tracked_dirty": False,
                "binary_sha256": ri.sha256_bytes(b"binary"),
            }),
            encoding="utf-8",
        )
        ri.check_candidate(run, evidence, binary, "aarch64-apple-darwin", "c" * 40)

    def test_retain_mode_writes_the_manifest_when_the_source_state_is_unchanged_after_generation(self) -> None:
        import release_inputs as ri

        root, out = self._fixture()
        same = ("c" * 40, False, b"lock")
        result = self._run_retained(root, out, states=[same, same])
        self.assertTrue((Path(result["output_dir"]) / ri.MANIFEST_NAME).is_file())

    def _assert_drift_refused(self, after: tuple[str, bool, bytes], what: str) -> None:
        import release_inputs as ri

        root, out = self._fixture()
        with self.assertRaisesRegex(grd.GenerateError, what):
            self._run_retained(root, out, states=[("c" * 40, False, b"lock"), after])
        (run,) = self._run_dirs(out)
        self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")
        self.assertEqual((run / grd.SBOM_NAME).read_text(encoding="utf-8"), "{}")
        self.assertFalse((run / ri.MANIFEST_NAME).exists())
        self.assertTrue((root / f"{grd.TEMP_STEM}.json").is_file())

    def test_retain_mode_refuses_a_manifest_when_the_commit_changed_during_generation(self) -> None:
        self._assert_drift_refused(("d" * 40, False, b"lock"), "changed during generation")

    def test_retain_mode_refuses_a_manifest_when_the_tree_became_dirty_during_generation(self) -> None:
        self._assert_drift_refused(("c" * 40, True, b"lock"), "changed during generation")

    def test_retain_mode_refuses_a_manifest_when_the_lockfile_changed_during_generation(self) -> None:
        self._assert_drift_refused(("c" * 40, False, b"other lock"), "changed during generation")

    def _consume(self, root: Path, run: Path) -> dict[str, str]:
        """Run the packager's candidate preflight on a generator run directory, with consistent build evidence."""
        import release_inputs as ri

        binary = root / "zeroclaw"
        binary.write_bytes(b"binary")
        evidence = root / "build-evidence.json"
        evidence.write_text(
            json.dumps({
                "schema": 1, "source_sha": "c" * 40, "target": "aarch64-apple-darwin", "features": ri.PROFILE_A_FEATURES,
                "profile": "dist", "cargo_lock_sha256": ri.sha256_bytes(b"lock"), "tracked_dirty": False,
                "binary_sha256": ri.sha256_bytes(b"binary"),
            }),
            encoding="utf-8",
        )
        return ri.check_candidate(run, evidence, binary, "aarch64-apple-darwin", "c" * 40)

    def test_the_output_of_a_failed_licence_step_is_refused_by_the_candidate_preflight(self) -> None:
        import release_inputs as ri

        root, out = self._fixture()
        with self.assertRaises(grd.GenerateError):
            self._run_retained(root, out, about_fails=True)
        (run,) = self._run_dirs(out)
        with self.assertRaisesRegex(ri.PreflightError, "manifest"):
            self._consume(root, run)

    def test_the_documents_kept_after_source_drift_are_refused_by_the_candidate_preflight(self) -> None:
        import release_inputs as ri

        root, out = self._fixture()
        with self.assertRaises(grd.GenerateError):
            self._run_retained(root, out, states=[("c" * 40, False, b"lock"), ("d" * 40, False, b"lock")])
        (run,) = self._run_dirs(out)
        self.assertTrue((run / grd.SBOM_NAME).is_file() and (run / grd.LICENCES_NAME).is_file())
        with self.assertRaisesRegex(ri.PreflightError, "manifest"):
            self._consume(root, run)

    def test_only_the_complete_run_is_consumable_when_a_failed_run_shares_the_out_dir(self) -> None:
        import release_inputs as ri

        failed_root, out = self._fixture()
        with self.assertRaises(grd.GenerateError):
            self._run_retained(failed_root, out, about_fails=True)
        (failed_run,) = self._run_dirs(out)
        good_root = Path(retained_dir())
        good = self._run_retained(good_root, out)
        good_run = Path(good["output_dir"])
        self.assertNotEqual(good_run, failed_run)
        self.assertEqual(self._consume(good_root, good_run)["source_sha"], "c" * 40)
        with self.assertRaises(ri.PreflightError):
            self._consume(failed_root, failed_run)
        self.assertFalse((failed_run / ri.MANIFEST_NAME).exists())

    def test_a_failed_licence_step_keeps_the_partial_output_and_the_scratch_file(self) -> None:
        root, out = self._fixture()
        with self.assertRaises(grd.GenerateError):
            self._run_retained(root, out, about_fails=True)
        self.assertTrue((root / f"{grd.TEMP_STEM}.json").is_file())
        (run,) = self._run_dirs(out)
        self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")
        self.assertFalse((run / grd.SBOM_NAME).exists())

    def test_a_reused_out_dir_keeps_earlier_documents_and_gets_a_new_private_directory(self) -> None:
        root, out = self._fixture()
        out.mkdir()
        (out / grd.SBOM_NAME).write_text("sentinel sbom", encoding="utf-8")
        (out / grd.LICENCES_NAME).write_text("sentinel licences", encoding="utf-8")
        self._run_retained(root, out)
        self.assertEqual((out / grd.SBOM_NAME).read_text(encoding="utf-8"), "sentinel sbom")
        self.assertEqual((out / grd.LICENCES_NAME).read_text(encoding="utf-8"), "sentinel licences")
        (run,) = self._run_dirs(out)
        self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")

    def test_a_second_run_in_the_same_checkout_is_refused_and_keeps_the_first_outputs(self) -> None:
        root, out = self._fixture()
        self._run_retained(root, out)
        with self.assertRaisesRegex(grd.GenerateError, "already exists"):
            self._run_retained(root, out)
        (run,) = self._run_dirs(out)
        self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")

    def test_two_runs_in_different_checkouts_share_an_out_dir_without_collision(self) -> None:
        first, out = self._fixture()
        second = Path(retained_dir())
        self._run_retained(first, out)
        self._run_retained(second, out)
        runs = self._run_dirs(out)
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertEqual((run / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")


class ArchiveContainsGeneratedFiles(unittest.TestCase):
    def test_a_build_without_the_generated_files_is_refused(self) -> None:
        tmp = retained_dir()
        base = Path(tmp)
        root, generated = base / "repo", base / "generated"
        root.mkdir()
        generated.mkdir()
        for name in pa.LICENCE_FILES:
            (root / name).write_text("x\n", encoding="utf-8")
        binary = base / "bin"
        binary.write_bytes(b"\x7fELF")
        with self.assertRaisesRegex(pa.ArchiveError, "missing licence or generated files"):
            pa.build(binary, "MVP-5.9", "aarch64-apple-darwin", base / "out", root, generated)

    def test_the_generated_files_are_packed_from_the_generated_directory(self) -> None:
        tmp = retained_dir()
        base = Path(tmp)
        root, generated = base / "repo", base / "generated"
        root.mkdir()
        generated.mkdir()
        for name in pa.LICENCE_FILES:
            (root / name).write_text("x\n", encoding="utf-8")
        for name in pa.GENERATED_FILES:
            (generated / name).write_text(f"{name} body\n", encoding="utf-8")
        binary = base / "bin"
        binary.write_bytes(b"\x7fELF")
        built = pa.build(binary, "MVP-5.9", "aarch64-apple-darwin", base / "out", root, generated)
        self.assertEqual(pa.verify(Path(built["archive"]))["entries"], 1 + len(pa.EXPECTED_FILES))


if __name__ == "__main__":
    unittest.main()


class ProfileFlags(unittest.TestCase):
    def test_default_is_the_shipped_feature_set(self) -> None:
        # MVP 6.0 ships profile A (founder decision of 2026-12-25), so the SBOM and the licence bundle
        # describe profile A by default. The MVP-4.0 and MVP-5.0 archives used the B feature set.
        self.assertEqual(
            grd.profile_flags(grd.DEFAULT_FEATURES),
            ("--no-default-features", "--features", "local-agent-minimal"),
        )

    def test_the_default_is_exactly_profile_a(self) -> None:
        self.assertEqual(set(grd.DEFAULT_FEATURES.split(",")), {"local-agent-minimal"})

    def test_the_deferred_b_feature_set_is_still_selectable(self) -> None:
        b = "local-agent-minimal,local-browser,local-desktop"
        self.assertEqual(grd.profile_flags(b), ("--no-default-features", "--features", b))

    def test_a_build_passes_its_own_feature_list(self) -> None:
        features = "local-agent-minimal,local-browser,local-desktop"
        self.assertEqual(grd.profile_flags(features)[-1], features)
