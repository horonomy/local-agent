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


def make_root(directory: Path) -> Path:
    root = directory / "repo"
    root.mkdir()
    for name in pa.LICENCE_FILES:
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
    entries = {name: (b"text", 0o644) for name in pa.LICENCE_FILES}
    entries[pa.BINARY_NAME] = (b"\x7fELF-fake", 0o755)
    return entries


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.root = make_root(self.dir)
        self.binary = self.dir / "zeroclaw-built"
        self.binary.write_bytes(b"\x7fELF-fake binary")

    def tearDown(self) -> None:
        self._tmp.cleanup()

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
        (self.root / "NOTICE").unlink()
        with self.assertRaisesRegex(pa.ArchiveError, "NOTICE"):
            self.build()

    def test_a_missing_binary_stops_the_build(self) -> None:
        self.binary.unlink()
        with self.assertRaisesRegex(pa.ArchiveError, "binary not found"):
            self.build()


class Verify(Base):
    def forged(self, entries: dict[str, tuple[bytes, int]], with_dir: bool = True) -> Path:
        archive = forge(self.dir / f"{STEM}.tar.gz", entries, with_dir)
        self.write_sums(archive)
        return archive

    def test_a_correct_forged_archive_passes(self) -> None:
        self.assertEqual(pa.verify(self.forged(good_entries()))["entries"], 6)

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
        archive = self.forged(good_entries())
        (archive.parent / "SHA256SUMS").unlink()
        with self.assertRaisesRegex(pa.ArchiveError, "checksum file not found"):
            pa.verify(archive)

    def test_a_wrongly_named_archive_is_rejected(self) -> None:
        other = self.dir / "release.tar.gz"
        other.write_bytes(b"x")
        with self.assertRaisesRegex(pa.ArchiveError, "unexpected archive name"):
            pa.verify(other)


if __name__ == "__main__":
    unittest.main()
