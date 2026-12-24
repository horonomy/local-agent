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
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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


class ArchiveContainsGeneratedFiles(unittest.TestCase):
    def test_a_build_without_the_generated_files_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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
        # The MVP-4.0 and MVP-5.0 archives were built with these three features, so the SBOM and the
        # licence bundle describe the browser and desktop dependencies of the distribution by default.
        self.assertEqual(
            grd.profile_flags(grd.DEFAULT_FEATURES),
            ("--no-default-features", "--features", "local-agent-minimal,local-browser,local-desktop"),
        )

    def test_the_default_is_a_superset_of_the_base_profile(self) -> None:
        self.assertEqual(
            set(grd.DEFAULT_FEATURES.split(",")),
            {"local-agent-minimal", "local-browser", "local-desktop"},
        )

    def test_the_base_profile_alone_is_still_selectable(self) -> None:
        self.assertEqual(
            grd.profile_flags("local-agent-minimal"),
            ("--no-default-features", "--features", "local-agent-minimal"),
        )

    def test_a_build_passes_its_own_feature_list(self) -> None:
        features = "local-agent-minimal,local-browser,local-desktop"
        self.assertEqual(grd.profile_flags(features)[-1], features)
