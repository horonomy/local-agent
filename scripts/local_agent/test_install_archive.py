"""Tests for install_archive.py: a clean install, a clean uninstall, and nothing else touched."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import install_archive as ia
import package_archive as pa

VERSION = "MVP-9.9"
TARGET = "aarch64-apple-darwin"
STEM = pa.archive_stem(VERSION, TARGET)


def tree(root: Path) -> list[str]:
    """Every path under root, symlinks listed as links, so a leftover file shows up in a diff."""
    return sorted(str(p.relative_to(root)) + ("@" if p.is_symlink() else "") for p in root.rglob("*"))


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        repo = self.dir / "repo"
        repo.mkdir()
        for name in pa.LICENCE_FILES:
            (repo / name).write_text(f"{name}\n", encoding="utf-8")
        binary = self.dir / "built"
        binary.write_bytes(b"\x7fELF-fake")
        built = pa.build(binary, VERSION, TARGET, self.dir / "dist", root=repo)
        self.archive = Path(built["archive"])
        self.home = self.dir / "home"
        self.prefix = self.home / ".local" / "share" / "local-agent"
        self.bin_dir = self.home / ".local" / "bin"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def install(self, **kwargs: bool) -> dict[str, object]:
        return ia.install(self.archive, self.prefix, self.bin_dir, **kwargs)

    def uninstall(self, **kwargs: object) -> dict[str, object]:
        return ia.uninstall(self.prefix, self.bin_dir, STEM, **kwargs)  # type: ignore[arg-type]


class InstallAndUninstall(Base):
    def test_install_writes_the_five_files_a_manifest_and_a_link(self) -> None:
        result = self.install()
        target = self.prefix / STEM
        self.assertEqual(sorted(p.name for p in target.iterdir()), sorted([*pa.EXPECTED_FILES, ia.MANIFEST_NAME]))
        binary = target / pa.BINARY_NAME
        self.assertTrue(binary.stat().st_mode & stat.S_IXUSR)
        self.assertEqual(Path(os.readlink(self.bin_dir / "zeroclaw")), binary)
        self.assertEqual(result["binary"], str(binary))

    def test_uninstall_leaves_the_home_exactly_as_the_install_found_it(self) -> None:
        before = tree(self.home)
        self.install()
        self.assertNotEqual(tree(self.home), before)
        self.uninstall()
        # The directories the installer created for itself stay (empty); no file or link may.
        leftovers = [p for p in tree(self.home) if p not in before and not (self.home / p.rstrip("@")).is_dir()]
        self.assertEqual(leftovers, [])

    def test_config_is_kept_unless_purge_is_requested_with_an_explicit_directory(self) -> None:
        config = self.home / ".zeroclaw"
        config.mkdir()
        (config / "config.toml").write_text("keep me\n", encoding="utf-8")
        self.install()
        self.uninstall()
        self.assertTrue((config / "config.toml").is_file())
        self.install()
        with self.assertRaisesRegex(ia.InstallError, "explicit --config-dir"):
            self.uninstall(purge_config=True)
        # A refused request must not leave a half-removed install behind.
        self.assertTrue((self.prefix / STEM / pa.BINARY_NAME).is_file())
        self.assertTrue((config / "config.toml").is_file())
        result = self.uninstall(purge_config=True, config_dir=config)
        self.assertTrue(result["config_removed"])
        self.assertFalse(config.exists())

    def test_reinstalling_the_same_version_needs_replace(self) -> None:
        self.install()
        with self.assertRaisesRegex(ia.InstallError, "already exists"):
            self.install()
        self.assertTrue(self.install(replace=True)["binary"])

    def test_a_foreign_file_at_the_link_path_is_never_overwritten(self) -> None:
        self.bin_dir.mkdir(parents=True)
        (self.bin_dir / "zeroclaw").write_text("someone else's tool\n", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "not overwriting"):
            self.install()
        self.assertEqual((self.bin_dir / "zeroclaw").read_text(encoding="utf-8"), "someone else's tool\n")
        self.assertFalse((self.prefix / STEM).exists())

    def test_uninstall_does_not_remove_a_link_that_points_elsewhere(self) -> None:
        self.install()
        link = self.bin_dir / "zeroclaw"
        link.unlink()
        elsewhere = self.dir / "other-zeroclaw"
        elsewhere.write_text("x", encoding="utf-8")
        link.symlink_to(elsewhere)
        self.assertFalse(self.uninstall()["link_removed"])
        self.assertTrue(link.is_symlink())

    def test_uninstall_without_a_manifest_removes_nothing(self) -> None:
        (self.prefix / STEM).mkdir(parents=True)
        (self.prefix / STEM / "precious.txt").write_text("data\n", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "no install manifest"):
            self.uninstall()
        self.assertTrue((self.prefix / STEM / "precious.txt").is_file())

    def test_uninstall_stops_when_the_directory_holds_a_file_it_did_not_install(self) -> None:
        self.install()
        (self.prefix / STEM / "user-notes.txt").write_text("mine\n", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "not part of the install"):
            self.uninstall()
        self.assertTrue((self.prefix / STEM / "user-notes.txt").is_file())


class Safety(Base):
    def test_an_invalid_archive_installs_nothing(self) -> None:
        self.archive.write_bytes(self.archive.read_bytes()[:-30])
        with self.assertRaisesRegex(ia.InstallError, "archive is not valid"):
            self.install()
        self.assertFalse(self.prefix.exists())

    def test_a_tampered_manifest_cannot_name_files_the_installer_never_wrote(self) -> None:
        self.install()
        (self.prefix / STEM / ia.MANIFEST_NAME).write_text('{"files": ["../../../victim"]}', encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "never writes"):
            self.uninstall()

    def test_an_unreadable_manifest_is_a_clean_error(self) -> None:
        self.install()
        (self.prefix / STEM / ia.MANIFEST_NAME).write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "unreadable manifest"):
            self.uninstall()

    def test_dangerous_prefixes_and_names_are_refused(self) -> None:
        for bad in (Path("/"), Path("/usr"), self.home):
            with self.subTest(prefix=str(bad)), self.assertRaises(ia.InstallError):
                ia.install(self.archive, bad, self.bin_dir)
        for name in ("", "..", "a/b"):
            with self.subTest(name=name), self.assertRaisesRegex(ia.InstallError, "invalid --name"):
                ia.uninstall(self.prefix, self.bin_dir, name)

    def test_purge_refuses_to_delete_the_home_directory(self) -> None:
        self.install()
        with self.assertRaisesRegex(ia.InstallError, "choose a dedicated directory"):
            self.uninstall(purge_config=True, config_dir=self.home)
        self.assertTrue(self.home.is_dir())


if __name__ == "__main__":
    unittest.main()
