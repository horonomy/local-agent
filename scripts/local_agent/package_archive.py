#!/usr/bin/env python3
"""Build and verify the Local Agent release archive (HORO-2411).

`build` packs a binary and the licence files into
`local-agent-minimal-<version>-<target>.tar.gz` plus a `SHA256SUMS` file. The prefix is the
archive and install-directory name used since MVP 1.0 and is kept so upgrades and uninstalls
keep working; it does not mean the contents lack the browser and desktop tools. The archive is
deterministic: entries are sorted, owner and time fields are fixed, and the gzip header
carries no time, so the same inputs always give the same bytes. `verify` re-reads an
archive and fails unless it has exactly the expected layout, an executable binary and a
matching checksum file.

Local only: nothing is uploaded, and the binary is never executed.

Usage:
  package_archive.py build --binary PATH --version MVP-6.0 --generated-dir DIR [--build-evidence FILE
                           --source-sha SHA] [--target T] [--out-dir DIR] [--allow-builder-paths]

MVP 6.0 and later need --build-evidence and --source-sha (see release_inputs.py); MVP 1.0 to 5.x do not.
  package_archive.py verify ARCHIVE [--checksums SHA256SUMS]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import platform
import re
import stat
import sys
import tarfile
import zlib
from pathlib import Path

import release_inputs

ROOT = Path(__file__).resolve().parents[2]
LICENCE_FILES = ("LICENSE-APACHE", "LICENSE-MIT", "NOTICE", "UPSTREAM.md")
# Produced per release by generate_release_docs.py (HORO-2412), not kept in the repository.
GENERATED_FILES = ("SBOM.cdx.json", "THIRD_PARTY_LICENSES.md")
BINARY_NAME = "zeroclaw"
EXPECTED_FILES = tuple(sorted((*LICENCE_FILES, *GENERATED_FILES, BINARY_NAME)))
NAME_PART = re.compile(r"[A-Za-z0-9._-]+")
CHECKSUM_LINE = re.compile(r"([0-9a-fA-F]{64})  ([^\s/\\]+)")


class ArchiveError(Exception):
    pass


def default_target() -> str:
    machine = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    system = {"Darwin": "apple-darwin", "Linux": "unknown-linux-gnu"}.get(platform.system(), platform.system().lower())
    return f"{machine}-{system}"


def archive_stem(version: str, target: str) -> str:
    return f"local-agent-minimal-{version}-{target}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _info(name: str, size: int, mode: int, directory: bool = False) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = 0 if directory else size
    info.mode = mode
    info.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


REMAP_HINT = (
    'rebuild with RUSTFLAGS="--remap-path-prefix=$HOME=/home/builder '
    '--remap-path-prefix=$PWD=/src" (set CARGO_HOME under $HOME or remap it too), '
    "or pass --allow-builder-paths to accept the leak knowingly"
)


def builder_path_hits(binary: Path, home: Path | None = None, extra_roots: tuple[Path, ...] | None = None) -> int:
    """Count builder-only directories in the binary (panic and source-location paths).

    A root counts only when followed by a path separator, so `/Users/bryant` does not
    match `/Users/bryantfoo`. The home directory and the cargo home are checked.
    """
    return builder_path_hits_in(binary.read_bytes(), home, extra_roots)


def builder_path_hits_in(data: bytes, home: Path | None = None, extra_roots: tuple[Path, ...] | None = None) -> int:
    """builder_path_hits on bytes already in memory, so the packer scans exactly what it archives."""
    if extra_roots is None:
        cargo_home = os.environ.get("CARGO_HOME")
        extra_roots = (Path(cargo_home),) if cargo_home else ()
    hits = 0
    for root in (home or Path.home(), *extra_roots):
        needle = str(root).rstrip("/").encode()
        if len(needle) < 5:  # a root-like directory would match everything
            continue
        hits += data.count(needle + b"/")
    return hits


def build(
    binary: Path,
    version: str,
    target: str,
    out_dir: Path,
    root: Path = ROOT,
    generated_dir: Path | None = None,
    allow_builder_paths: bool = False,
    home: Path | None = None,
    extra_roots: tuple[Path, ...] | None = None,
    build_evidence: Path | None = None,
    source_sha: str | None = None,
) -> dict[str, str]:
    for label, value in (("version", version), ("target", target)):
        if NAME_PART.fullmatch(value) is None:
            raise ArchiveError(f"invalid {label}: {value!r} (letters, digits, dot, dash and underscore only)")
    if not binary.is_file():
        raise ArchiveError(f"binary not found: {binary}")
    # Every input is read exactly once; the same bytes are scanned, checked against the evidence,
    # archived and digested, so a file changing during the run cannot split those steps.
    binary_data = binary.read_bytes()
    hits = 0 if allow_builder_paths else builder_path_hits_in(binary_data, home, extra_roots)
    if hits:
        raise ArchiveError(f"the binary embeds the builder's home directory ({hits} times); {REMAP_HINT}")
    sources = {name: root / name for name in LICENCE_FILES}
    sources.update({name: (generated_dir or root) / name for name in GENERATED_FILES})
    missing = [name for name, path in sources.items() if not path.is_file()]
    preflight = release_inputs.preflight_required(version) or build_evidence is not None or source_sha is not None
    if preflight and (build_evidence is None or source_sha is None or generated_dir is None):
        raise ArchiveError(
            f"{version} needs the candidate preflight: pass generated_dir, build_evidence and source_sha together"
        )
    if missing:
        raise ArchiveError(f"missing licence or generated files: {', '.join(missing)}")
    contents = {name: path.read_bytes() for name, path in sources.items()}
    if preflight:
        try:
            release_inputs.check_candidate_bytes(
                generated_dir, build_evidence, binary_data, {name: contents[name] for name in GENERATED_FILES}, target, source_sha
            )
        except release_inputs.PreflightError as error:
            raise ArchiveError(str(error)) from error
    contents[BINARY_NAME] = binary_data
    stem = archive_stem(version, target)
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{stem}.tar.gz"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(_info(f"{stem}/", 0, 0o755, directory=True))
        for name in EXPECTED_FILES:
            data = contents[name]
            mode = 0o755 if name == BINARY_NAME else 0o644
            tar.addfile(_info(f"{stem}/{name}", len(data), mode), io.BytesIO(data))
    with archive.open("wb") as handle, gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0) as gz:
        gz.write(raw.getvalue())
    digest = sha256_file(archive)
    (out_dir / "SHA256SUMS").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return {"archive": str(archive), "sha256": digest, "binary_sha256": hashlib.sha256(binary_data).hexdigest()}


def verify(archive: Path, checksums: Path | None = None) -> dict[str, object]:
    if not archive.is_file():
        raise ArchiveError(f"archive not found: {archive}")
    return verify_bytes(archive.read_bytes(), archive.name, checksums or archive.parent / "SHA256SUMS")


def verify_bytes(data: bytes, name: str, checksums: Path) -> dict[str, object]:
    """Verify archive bytes already in memory, so a caller can install exactly what was checked."""
    stem = name.removesuffix(".tar.gz")
    if not stem.startswith("local-agent-minimal-") or name == stem:
        raise ArchiveError(f"unexpected archive name: {name}")
    digest = hashlib.sha256(data).hexdigest()
    if not checksums.is_file():
        raise ArchiveError(f"checksum file not found: {checksums}")
    if read_checksums(checksums).get(name) != digest:
        raise ArchiveError(f"SHA256SUMS does not match {name}")
    try:
        binary_sha, entries = inspect(io.BytesIO(data), stem)
    except (EOFError, zlib.error, UnicodeDecodeError, tarfile.TarError) as error:
        raise ArchiveError(f"unreadable archive: {error}") from error
    return {"archive": name, "sha256": digest, "binary_sha256": binary_sha, "entries": entries}


def read_checksums(path: Path) -> dict[str, str]:
    """Parse `<sha256>  <file>` lines strictly; any other line, or a repeated name, is an error."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ArchiveError(f"{path.name} is not UTF-8 text") from error
    recorded: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        match = CHECKSUM_LINE.fullmatch(line)
        if match is None:
            raise ArchiveError(f"{path.name}:{number}: not a `<sha256>  <file>` line")
        name = match.group(2)
        if name in recorded:
            raise ArchiveError(f"{path.name}:{number}: {name} is listed twice")
        recorded[name] = match.group(1).lower()
    return recorded


def inspect(archive: io.BytesIO, stem: str) -> tuple[str, int]:
    """Check the layout and the binary without extracting anything to disk."""
    members: dict[str, tarfile.TarInfo] = {}
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.name in members:
                raise ArchiveError(f"duplicate entry: {member.name}")
            stray = sorted(set(member.pax_headers) - {"path"})
            if stray:
                raise ArchiveError(f"unexpected extended header on {member.name}: {stray}")
            members[member.name] = member
        expected = {stem: "dir", **{f"{stem}/{name}": "file" for name in EXPECTED_FILES}}
        actual = {name.rstrip("/"): ("dir" if m.isdir() else "file" if m.isreg() else "other") for name, m in members.items()}
        if actual != expected:
            extra = sorted(set(actual) - set(expected))
            absent = sorted(set(expected) - set(actual))
            wrong = sorted(n for n in expected if n in actual and actual[n] != expected[n])
            raise ArchiveError(f"layout mismatch: unexpected {extra}, missing {absent}, wrong type {wrong}")
        binary = members[f"{stem}/{BINARY_NAME}"]
        if not binary.mode & stat.S_IXUSR:
            raise ArchiveError("the binary is not executable")
        if binary.size == 0:
            raise ArchiveError("the binary is empty")
        handle = tar.extractfile(binary)
        if handle is None:
            raise ArchiveError("the binary cannot be read")
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest(), len(actual)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("--binary", type=Path, required=True)
    build_cmd.add_argument("--version", required=True, help="for example MVP-6.0")
    build_cmd.add_argument("--target", default=default_target())
    build_cmd.add_argument("--out-dir", type=Path, default=Path("."))
    build_cmd.add_argument("--generated-dir", type=Path, required=True, help="holds SBOM.cdx.json and THIRD_PARTY_LICENSES.md")
    build_cmd.add_argument("--build-evidence", type=Path, help="build evidence JSON of the candidate binary (required except for MVP 1.0 to 5.x)")
    build_cmd.add_argument("--source-sha", help="the full commit id the candidate must be built from (required except for MVP 1.0 to 5.x)")
    build_cmd.add_argument("--allow-builder-paths", action="store_true", help="accept a binary that embeds the builder's home path")
    verify_cmd = sub.add_parser("verify")
    verify_cmd.add_argument("archive", type=Path)
    verify_cmd.add_argument("--checksums", type=Path)
    args = parser.parse_args()
    try:
        result = (
            build(
                args.binary, args.version, args.target, args.out_dir,
                generated_dir=args.generated_dir, allow_builder_paths=args.allow_builder_paths,
                build_evidence=args.build_evidence, source_sha=args.source_sha,
            )
            if args.command == "build"
            else verify(args.archive, args.checksums)
        )
    except (ArchiveError, tarfile.TarError, OSError) as error:
        print(f"package_archive: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
