"""Tests for package_archive.py: a deterministic, exactly-shaped release archive."""

from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

import package_archive as pa

VERSION = "MVP-9.9"
TARGET = "aarch64-apple-darwin"
STEM = pa.archive_stem(VERSION, TARGET)


def make_root(directory: Path, omit: tuple[str, ...] = ()) -> Path:
    """A repo-shaped directory with every licence and generated file except those named in omit."""
    root = directory / "repo"
    root.mkdir()
    for name in (*pa.LICENCE_FILES, *pa.GENERATED_FILES):
        if name in omit:
            continue
        (root / name).write_text(f"{name} text\n", encoding="utf-8")
    return root


def forge(path: Path, entries: dict[str, tuple[bytes, int]], with_dir: bool = True) -> Path:
    """Write a gzip tar with arbitrary entries so the verifier can be shown to reject them."""
    with tarfile.open(path, "w:gz") as tar:
        if with_dir:
            info = tarfile.TarInfo(STEM)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        for name, (data, mode) in entries.items():
            info = tarfile.TarInfo(f"{STEM}/{name}")
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))
    return path


def good_entries() -> dict[str, tuple[bytes, int]]:
    entries = {name: (b"text", 0o644) for name in (*pa.LICENCE_FILES, *pa.GENERATED_FILES)}
    entries[pa.BINARY_NAME] = (b"\x7fELF-fake", 0o755)
    return entries


class Base(unittest.TestCase):
    def setUp(self) -> None:
        # A fresh directory that no test deletes: the suite must leave every fixture in place.
        self.dir = Path(tempfile.mkdtemp(prefix="local-agent-pa-"))
        self.root = make_root(self.dir)
        self.binary = self.dir / "zeroclaw-built"
        self.binary.write_bytes(b"\x7fELF-fake binary")

    def build(self, name: str = "out") -> dict[str, str]:
        return pa.build(self.binary, VERSION, TARGET, self.dir / name, root=self.root)

    def write_sums(self, archive: Path) -> None:
        (archive.parent / "SHA256SUMS").write_text(f"{pa.sha256_file(archive)}  {archive.name}\n", encoding="utf-8")


class Build(Base):
    def test_a_built_archive_verifies_and_reports_the_binary_hash(self) -> None:
        built = self.build()
        report = pa.verify(Path(built["archive"]))
        self.assertEqual(report["entries"], 1 + len(pa.EXPECTED_FILES))
        self.assertEqual(report["binary_sha256"], built["binary_sha256"])
        self.assertEqual(report["sha256"], built["sha256"])

    def test_two_builds_are_byte_identical(self) -> None:
        first, second = self.build("a"), self.build("b")
        self.assertEqual(Path(first["archive"]).read_bytes(), Path(second["archive"]).read_bytes())
        self.assertEqual(first["sha256"], second["sha256"])

    def test_the_archive_has_exactly_the_expected_entries_with_fixed_metadata(self) -> None:
        with tarfile.open(self.build()["archive"]) as tar:
            members = tar.getmembers()
        self.assertEqual(sorted(m.name for m in members), sorted([STEM, *(f"{STEM}/{n}" for n in pa.EXPECTED_FILES)]))
        self.assertTrue(all(m.mtime == 0 and m.uid == 0 and m.gid == 0 for m in members))
        self.assertFalse(any(m.name.rsplit("/", 1)[-1].startswith("._") for m in members))
        modes = {m.name.rsplit("/", 1)[-1]: m.mode for m in members if m.isreg()}
        self.assertEqual(modes[pa.BINARY_NAME], 0o755)
        self.assertEqual(modes["NOTICE"], 0o644)

    def test_a_missing_licence_file_stops_the_build(self) -> None:
        (self.dir / "without-notice").mkdir()
        self.root = make_root(self.dir / "without-notice", omit=("NOTICE",))
        with self.assertRaisesRegex(pa.ArchiveError, "NOTICE"):
            self.build()

    def test_a_version_or_target_with_a_path_separator_is_refused(self) -> None:
        for version, target in (("../../esc", TARGET), (VERSION, "a/b"), ("", TARGET), ("MVP 6", TARGET)):
            with self.subTest(version=version, target=target), self.assertRaisesRegex(pa.ArchiveError, "invalid"):
                pa.build(self.binary, version, target, self.dir / "out", root=self.root)
        self.assertFalse((self.dir / "out").exists())

    def test_a_missing_binary_stops_the_build(self) -> None:
        self.binary = self.dir / "never-built"
        with self.assertRaisesRegex(pa.ArchiveError, "binary not found"):
            self.build()


class BuilderPaths(Base):
    HOME = Path("/Users/fixture-builder")

    def test_a_binary_embedding_the_builder_home_is_refused_with_a_remap_hint(self) -> None:
        self.binary.write_bytes(b"\x7fELF panic at /Users/fixture-builder/.cargo/registry/src/x.rs")
        with self.assertRaisesRegex(pa.ArchiveError, "remap-path-prefix"):
            pa.build(self.binary, VERSION, TARGET, self.dir / "out", root=self.root, home=self.HOME, extra_roots=())

    def test_accepting_the_leak_explicitly_still_builds(self) -> None:
        self.binary.write_bytes(b"\x7fELF panic at /Users/fixture-builder/.cargo/registry/src/x.rs")
        result = pa.build(
            self.binary, VERSION, TARGET, self.dir / "out", root=self.root, home=self.HOME, allow_builder_paths=True, extra_roots=()
        )
        self.assertTrue(Path(result["archive"]).is_file())

    def test_a_remapped_binary_builds(self) -> None:
        self.binary.write_bytes(b"\x7fELF panic at /home/builder/.cargo/registry/src/x.rs")
        result = pa.build(self.binary, VERSION, TARGET, self.dir / "out", root=self.root, home=self.HOME, extra_roots=())
        self.assertTrue(Path(result["archive"]).is_file())

    def test_a_longer_user_name_with_the_same_prefix_is_not_a_hit(self) -> None:
        self.binary.write_bytes(b"\x7fELF /Users/fixture-builder-two/x.rs")
        self.assertEqual(pa.builder_path_hits(self.binary, self.HOME, ()), 0)

    def test_a_cargo_home_outside_the_home_directory_is_checked(self) -> None:
        self.binary.write_bytes(b"\x7fELF /opt/cargo-home/registry/src/x.rs")
        self.assertEqual(pa.builder_path_hits(self.binary, self.HOME, (Path("/opt/cargo-home"),)), 1)

    def test_a_root_like_home_does_not_match_everything(self) -> None:
        self.assertEqual(pa.builder_path_hits(self.binary, Path("/")), 0)


class Verify(Base):
    def forged(self, entries: dict[str, tuple[bytes, int]], with_dir: bool = True) -> Path:
        archive = forge(self.dir / f"{STEM}.tar.gz", entries, with_dir)
        self.write_sums(archive)
        return archive

    def test_a_correct_forged_archive_passes(self) -> None:
        self.assertEqual(pa.verify(self.forged(good_entries()))["entries"], 1 + len(pa.EXPECTED_FILES))

    def test_an_appledouble_metadata_entry_is_rejected(self) -> None:
        entries = good_entries()
        entries["._zeroclaw"] = (b"AppleDouble", 0o644)
        with self.assertRaisesRegex(pa.ArchiveError, r"unexpected \['.*\._zeroclaw"):
            pa.verify(self.forged(entries))

    def test_a_missing_licence_entry_is_rejected(self) -> None:
        entries = good_entries()
        del entries["LICENSE-MIT"]
        with self.assertRaisesRegex(pa.ArchiveError, "missing .*LICENSE-MIT"):
            pa.verify(self.forged(entries))

    def test_a_missing_top_directory_entry_is_rejected(self) -> None:
        with self.assertRaisesRegex(pa.ArchiveError, "layout mismatch"):
            pa.verify(self.forged(good_entries(), with_dir=False))

    def test_a_non_executable_binary_is_rejected(self) -> None:
        entries = good_entries()
        entries[pa.BINARY_NAME] = (b"x", 0o644)
        with self.assertRaisesRegex(pa.ArchiveError, "not executable"):
            pa.verify(self.forged(entries))

    def test_an_empty_binary_is_rejected(self) -> None:
        entries = good_entries()
        entries[pa.BINARY_NAME] = (b"", 0o755)
        with self.assertRaisesRegex(pa.ArchiveError, "empty"):
            pa.verify(self.forged(entries))

    def test_a_checksum_that_does_not_match_is_rejected(self) -> None:
        archive = self.forged(good_entries())
        (archive.parent / "SHA256SUMS").write_text(f"{'0' * 64}  {archive.name}\n", encoding="utf-8")
        with self.assertRaisesRegex(pa.ArchiveError, "SHA256SUMS does not match"):
            pa.verify(archive)

    def test_a_missing_checksum_file_is_rejected(self) -> None:
        archive = forge(self.dir / f"{STEM}.tar.gz", good_entries())
        with self.assertRaisesRegex(pa.ArchiveError, "checksum file not found"):
            pa.verify(archive)

    def test_hostile_checksum_files_give_a_clean_error_not_a_traceback(self) -> None:
        archive = self.forged(good_entries())
        sums = archive.parent / "SHA256SUMS"
        digest = pa.sha256_file(archive)
        hostile = {
            "one token": b"onlyonetoken\n",
            "not utf-8": b"\xff\xfe\x00bad\n",
            "trailing junk": f"{digest}  {archive.name} extra\n".encode(),
            "path in name": f"{digest}  ../{archive.name}\n".encode(),
            "short digest": f"{digest[:40]}  {archive.name}\n".encode(),
            "listed twice": f"{digest}  {archive.name}\n{digest}  {archive.name}\n".encode(),
        }
        for label, content in hostile.items():
            sums.write_bytes(content)
            with self.subTest(label), self.assertRaises(pa.ArchiveError):
                pa.verify(archive)

    def test_an_uppercase_digest_is_accepted(self) -> None:
        archive = self.forged(good_entries())
        (archive.parent / "SHA256SUMS").write_text(f"{pa.sha256_file(archive).upper()}  {archive.name}\n", encoding="utf-8")
        self.assertEqual(pa.verify(archive)["entries"], 1 + len(pa.EXPECTED_FILES))

    def test_a_truncated_archive_gives_a_clean_error(self) -> None:
        archive = self.forged(good_entries())
        archive.write_bytes(archive.read_bytes()[:-20])
        self.write_sums(archive)
        with self.assertRaisesRegex(pa.ArchiveError, "unreadable archive"):
            pa.verify(archive)

    def test_a_non_archive_file_gives_a_clean_error(self) -> None:
        archive = self.dir / f"{STEM}.tar.gz"
        archive.write_bytes(b"this is not gzip")
        self.write_sums(archive)
        with self.assertRaisesRegex(pa.ArchiveError, "unreadable archive"):
            pa.verify(archive)

    def test_a_symlink_named_like_the_binary_is_rejected_with_its_type(self) -> None:
        archive = self.dir / f"{STEM}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            directory = tarfile.TarInfo(STEM)
            directory.type = tarfile.DIRTYPE
            tar.addfile(directory)
            for name, (data, mode) in good_entries().items():
                info = tarfile.TarInfo(f"{STEM}/{name}")
                if name == pa.BINARY_NAME:
                    info.type, info.linkname, info.mode = tarfile.SYMTYPE, "/bin/sh", 0o755
                    tar.addfile(info)
                else:
                    info.size, info.mode = len(data), mode
                    tar.addfile(info, io.BytesIO(data))
        self.write_sums(archive)
        with self.assertRaisesRegex(pa.ArchiveError, "wrong type"):
            pa.verify(archive)

    def test_an_extra_extended_header_is_rejected(self) -> None:
        archive = self.dir / f"{STEM}.tar.gz"
        with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as tar:
            directory = tarfile.TarInfo(STEM)
            directory.type = tarfile.DIRTYPE
            tar.addfile(directory)
            for name, (data, mode) in good_entries().items():
                info = tarfile.TarInfo(f"{STEM}/{name}")
                info.size, info.mode = len(data), mode
                if name == "NOTICE":
                    info.pax_headers = {"comment": "smuggled"}
                tar.addfile(info, io.BytesIO(data))
        self.write_sums(archive)
        with self.assertRaisesRegex(pa.ArchiveError, "extended header"):
            pa.verify(archive)

    def test_a_wrongly_named_archive_is_rejected(self) -> None:
        other = self.dir / "release.tar.gz"
        other.write_bytes(b"x")
        with self.assertRaisesRegex(pa.ArchiveError, "unexpected archive name"):
            pa.verify(other)


if __name__ == "__main__":
    unittest.main()
