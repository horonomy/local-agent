"""Tests for install_archive.py: a clean install, a clean uninstall, and nothing else touched."""

from __future__ import annotations

import io
import os
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import install_archive as ia
import package_archive as pa

VERSION = "MVP-5.9"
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
        for name in (*pa.LICENCE_FILES, *pa.GENERATED_FILES):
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
        self.assertEqual(tree(self.home), before)

    def test_uninstall_after_replace_still_removes_the_directories_the_first_install_created(self) -> None:
        before = tree(self.home)
        self.install()
        self.install(replace=True)
        self.uninstall()
        self.assertEqual(tree(self.home), before)

    def test_directories_that_existed_before_the_install_are_kept(self) -> None:
        self.bin_dir.mkdir(parents=True)
        before = tree(self.home)
        self.install()
        self.uninstall()
        self.assertEqual(tree(self.home), before)
        self.assertTrue(self.bin_dir.is_dir())

    def test_a_created_directory_the_user_filled_is_left_alone(self) -> None:
        self.install()
        (self.prefix / "notes.txt").write_text("mine\n", encoding="utf-8")
        self.uninstall()
        self.assertEqual((self.prefix / "notes.txt").read_text(encoding="utf-8"), "mine\n")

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

    def test_a_refused_uninstall_leaves_the_whole_install_intact(self) -> None:
        self.install()
        (self.prefix / STEM / "user-notes.txt").write_text("mine\n", encoding="utf-8")
        before = tree(self.home)
        with self.assertRaises(ia.InstallError):
            self.uninstall()
        self.assertEqual(tree(self.home), before, "a refused uninstall must not remove anything")
        self.assertTrue((self.bin_dir / ia.LINK_NAME).exists(), "the link must still resolve")

    def test_replace_refuses_a_directory_without_a_manifest(self) -> None:
        (self.prefix / STEM).mkdir(parents=True)
        (self.prefix / STEM / "precious.txt").write_text("data\n", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "no install manifest"):
            self.install(replace=True)
        self.assertTrue((self.prefix / STEM / "precious.txt").is_file())

    def test_replace_refuses_an_install_that_holds_user_files(self) -> None:
        self.install()
        (self.prefix / STEM / "user-notes.txt").write_text("mine\n", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "not part of the install"):
            self.install(replace=True)
        self.assertTrue((self.prefix / STEM / "user-notes.txt").is_file())

    def test_a_directory_named_like_an_installed_file_is_refused_before_any_removal(self) -> None:
        self.install()
        target = self.prefix / STEM
        (target / pa.BINARY_NAME).unlink()
        (target / pa.BINARY_NAME).mkdir()
        (target / pa.BINARY_NAME / "user.txt").write_text("mine\n", encoding="utf-8")
        before = tree(self.home)
        with self.assertRaisesRegex(ia.InstallError, "not part of the install"):
            self.uninstall()
        self.assertEqual(tree(self.home), before)
        with self.assertRaisesRegex(ia.InstallError, "not part of the install"):
            self.install(replace=True)
        self.assertTrue((target / pa.BINARY_NAME / "user.txt").is_file())

    def test_the_installed_bytes_are_the_verified_bytes_even_if_the_file_is_swapped(self) -> None:
        real_verify_bytes = pa.verify_bytes
        verified = self.archive.read_bytes()

        def verify_then_swap(data: bytes, *args: object, **kwargs: object) -> dict[str, object]:
            result = real_verify_bytes(data, *args, **kwargs)  # type: ignore[arg-type]
            self.archive.write_bytes(b"swapped after verification")
            return result

        with mock.patch.object(pa, "verify_bytes", verify_then_swap):
            self.install()
        installed = self.prefix / STEM / pa.BINARY_NAME
        with tarfile.open(fileobj=io.BytesIO(verified), mode="r:gz") as tar:
            handle = tar.extractfile(f"{STEM}/{pa.BINARY_NAME}")
            assert handle is not None
            self.assertEqual(installed.read_bytes(), handle.read())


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


class Hardening(Base):
    """Findings from the independent review of the first version."""

    def test_a_failed_replace_keeps_the_working_install(self) -> None:
        self.install()
        before = tree(self.home)
        old_binary = (self.prefix / STEM / pa.BINARY_NAME).read_bytes()
        self.bin_dir.chmod(0o500)  # the link swap cannot create its temporary link
        try:
            with self.assertRaises(OSError):
                self.install(replace=True)
        finally:
            self.bin_dir.chmod(0o700)
        self.assertEqual((self.prefix / STEM / pa.BINARY_NAME).read_bytes(), old_binary)
        self.assertEqual(Path(os.readlink(self.bin_dir / "zeroclaw")), self.prefix / STEM / pa.BINARY_NAME)
        self.assertEqual(tree(self.home), before, "a failed replace left staging or old directories behind")

    def test_a_successful_replace_leaves_no_staging_directory(self) -> None:
        self.install()
        self.install(replace=True)
        self.assertEqual(sorted(p.name for p in self.prefix.iterdir()), [STEM])

    def test_system_and_shared_directories_are_refused_in_every_spelling(self) -> None:
        for bad in ("/etc", "/private/etc", "/private/var", "/var", "/tmp", "/Users", "/Volumes", "/"):
            with self.subTest(prefix=bad), self.assertRaises(ia.InstallError):
                ia.install(self.archive, Path(bad), self.bin_dir)

    def test_the_home_directory_its_parents_and_a_case_variant_are_refused(self) -> None:
        for bad in (self.home, self.home.parent, Path(str(self.home) + "/."), Path(str(self.home).upper())):
            with self.subTest(prefix=str(bad)), self.assertRaises(ia.InstallError):
                ia.install(self.archive, bad, self.bin_dir)

    def test_purge_refuses_a_directory_that_is_not_a_config_directory(self) -> None:
        self.install()
        shared = self.dir / "shared-scratch"
        shared.mkdir()
        (shared / "someone-elses-file").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "not a Local Agent config directory"):
            self.uninstall(purge_config=True, config_dir=shared)
        self.assertTrue((shared / "someone-elses-file").is_file())
        self.assertTrue((self.prefix / STEM / pa.BINARY_NAME).is_file(), "a refused purge must not remove the install")

    def test_purge_does_not_follow_a_symlinked_config_directory(self) -> None:
        self.install()
        real = self.dir / "real-config"
        real.mkdir()
        (real / "config.toml").write_text("x", encoding="utf-8")
        link = self.home / ".zeroclaw"
        link.symlink_to(real)
        with self.assertRaisesRegex(ia.InstallError, "symlink"):
            self.uninstall(purge_config=True, config_dir=link)
        self.assertTrue((real / "config.toml").is_file())

    def test_purge_refuses_a_directory_that_contains_the_install(self) -> None:
        self.install()
        (self.home / ".local" / "config.toml").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(ia.InstallError, "must not contain"):
            self.uninstall(purge_config=True, config_dir=self.home / ".local")
        self.assertTrue((self.prefix / STEM / pa.BINARY_NAME).is_file())

    def test_a_symlinked_install_directory_is_never_followed(self) -> None:
        other = self.dir / "other-install"
        other.mkdir()
        for name in (*pa.EXPECTED_FILES, ia.MANIFEST_NAME):
            (other / name).write_text("{}" if name == ia.MANIFEST_NAME else "x", encoding="utf-8")
        (other / ia.MANIFEST_NAME).write_text(json_files(), encoding="utf-8")
        self.prefix.mkdir(parents=True)
        (self.prefix / STEM).symlink_to(other)
        with self.assertRaisesRegex(ia.InstallError, "symlink"):
            self.uninstall()
        self.assertTrue((other / pa.BINARY_NAME).is_file(), "files behind the symlink were deleted")
        with self.assertRaisesRegex(ia.InstallError, "symlink"):
            self.install(replace=True)

    def test_a_foreign_link_into_the_prefix_is_not_mistaken_for_ours(self) -> None:
        self.bin_dir.mkdir(parents=True)
        (self.prefix / "x").mkdir(parents=True)
        (self.prefix / "x" / "y").write_text("not an install", encoding="utf-8")
        (self.bin_dir / "zeroclaw").symlink_to(self.prefix / "x" / "y")
        with self.assertRaisesRegex(ia.InstallError, "not overwriting"):
            self.install()

    def test_a_bin_dir_that_is_a_file_leaves_nothing_behind(self) -> None:
        self.bin_dir.parent.mkdir(parents=True)
        self.bin_dir.write_text("a file", encoding="utf-8")
        with self.assertRaises(OSError):
            self.install()
        self.assertEqual([p for p in self.prefix.rglob("*")] if self.prefix.exists() else [], [])


def json_files() -> str:
    import json

    return json.dumps({"files": list(pa.EXPECTED_FILES)})


if __name__ == "__main__":
    unittest.main()
