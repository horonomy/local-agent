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
            mock.patch.object(grd, "profile_crates", return_value={("a", "1")}),
            mock.patch.object(grd, "_workspace_dirs", return_value=[root]),
        ):
            with self.assertRaisesRegex(grd.GenerateError, "already exists"):
                grd.generate(root / "out", "aarch64-apple-darwin", root)
        self.assertEqual(leftover.read_text(encoding="utf-8"), "keep")

    def _run_retained(self, root: Path, retain: Path, out: Path, about_fails: bool = False) -> None:
        def fake_run(argv: list[str], cwd: Path) -> None:
            if argv[1] == "cyclonedx":
                (root / f"{grd.TEMP_STEM}.json").write_text("{}", encoding="utf-8")
            else:
                Path(argv[argv.index("-o") + 1]).write_text("licences", encoding="utf-8")
                if about_fails:
                    raise grd.GenerateError("cargo about failed")

        with (
            mock.patch.object(grd, "check_lockfile"),
            mock.patch.object(grd, "profile_crates", return_value={("a", "1")}),
            mock.patch.object(grd, "_workspace_dirs", return_value=[root]),
            mock.patch.object(grd, "_run", side_effect=fake_run),
            mock.patch.object(grd, "normalise_sbom", return_value="{}"),
        ):
            grd.generate(out, "aarch64-apple-darwin", root, retain_dir=retain)

    def _fixture(self) -> tuple[Path, Path, Path]:
        root = Path(retained_dir())
        return root, root / "kept", root / "out"

    @staticmethod
    def _run_dirs(retain: Path) -> list[Path]:
        return sorted(p for p in retain.iterdir() if p.name.startswith("run-"))

    def test_retain_dir_keeps_the_intermediate_cyclonedx_file_and_the_unfinished_licence_file(self) -> None:
        root, retain, out = self._fixture()
        with self.assertRaises(grd.GenerateError):
            self._run_retained(root, retain, out, about_fails=True)
        self.assertFalse((root / f"{grd.TEMP_STEM}.json").exists())
        (run,) = self._run_dirs(retain)
        self.assertEqual(sorted(p.name for p in run.iterdir() if p.name[0].isdigit()), [f"000-{root.name}-{grd.TEMP_STEM}.json"])
        self.assertEqual((run / f".{grd.LICENCES_NAME}.tmp").read_text(encoding="utf-8"), "licences")

    def test_retain_dir_on_success_keeps_the_intermediate_file_and_publishes_the_documents(self) -> None:
        root, retain, out = self._fixture()
        self._run_retained(root, retain, out)
        (run,) = self._run_dirs(retain)
        self.assertEqual(len([p for p in run.iterdir() if p.name[0].isdigit()]), 1)
        self.assertEqual((out / grd.LICENCES_NAME).read_text(encoding="utf-8"), "licences")
        self.assertTrue((out / grd.SBOM_NAME).is_file())

    def test_two_runs_in_one_retain_dir_get_separate_private_directories_and_keep_both(self) -> None:
        root, retain, _ = self._fixture()
        self._run_retained(root, retain, root / "out1")
        self._run_retained(root, retain, root / "out2")
        first, second = self._run_dirs(retain)
        self.assertNotEqual(first, second)
        for run in (first, second):
            self.assertEqual(len([p for p in run.iterdir() if p.name[0].isdigit()]), 1)

    def test_a_reused_out_dir_never_loses_the_existing_documents_and_the_new_ones_are_retained(self) -> None:
        root, retain, out = self._fixture()
        out.mkdir()
        (out / grd.SBOM_NAME).write_text("sentinel sbom", encoding="utf-8")
        (out / grd.LICENCES_NAME).write_text("sentinel licences", encoding="utf-8")
        with self.assertRaisesRegex(grd.GenerateError, "never overwrites"):
            self._run_retained(root, retain, out)
        self.assertEqual((out / grd.SBOM_NAME).read_text(encoding="utf-8"), "sentinel sbom")
        self.assertEqual((out / grd.LICENCES_NAME).read_text(encoding="utf-8"), "sentinel licences")
        (run,) = self._run_dirs(retain)
        self.assertEqual((run / f".{grd.SBOM_NAME}.tmp").read_text(encoding="utf-8"), "{}")
        self.assertEqual((run / f".{grd.LICENCES_NAME}.tmp").read_text(encoding="utf-8"), "licences")

    def test_an_existing_licence_document_blocks_publication_without_leaving_a_new_sbom_behind(self) -> None:
        root, retain, out = self._fixture()
        out.mkdir()
        (out / grd.LICENCES_NAME).write_text("sentinel licences", encoding="utf-8")
        with self.assertRaisesRegex(grd.GenerateError, "never overwrites"):
            self._run_retained(root, retain, out)
        self.assertFalse((out / grd.SBOM_NAME).exists())
        self.assertEqual((out / grd.LICENCES_NAME).read_text(encoding="utf-8"), "sentinel licences")

    def test_keep_never_replaces_a_file_that_already_exists_in_the_run_directory(self) -> None:
        run = Path(retained_dir())
        (run / "name").write_text("sentinel", encoding="utf-8")
        source = run / "source"
        source.write_text("new", encoding="utf-8")
        grd._keep(source, run, "name")
        self.assertEqual((run / "name").read_text(encoding="utf-8"), "sentinel")
        self.assertEqual((run / "name.1").read_text(encoding="utf-8"), "new")
        self.assertFalse(source.exists())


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
            pa.build(binary, "MVP-6.0", "aarch64-apple-darwin", base / "out", root, generated)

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
        built = pa.build(binary, "MVP-6.0", "aarch64-apple-darwin", base / "out", root, generated)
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
