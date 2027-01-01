#!/usr/bin/env python3
"""Install and uninstall a verified Local Agent release archive (HORO-2411).

`install` first runs the same verification as `package_archive.py verify`, stages the
archive's five files in a hidden directory under the prefix, and only then moves them to
`<prefix>/<archive name>/` and links `<bin-dir>/zeroclaw` to the binary. A failed install, or
a failed `--replace`, leaves the previous state in place. An `INSTALL_MANIFEST.json` records
exactly what was written. `uninstall` removes only what that manifest lists, plus any directory the install created for
itself while it is still empty. Your
configuration directory is left alone unless you pass `--purge-config` together with an
explicit `--config-dir` that holds a `config.toml`.

Local only: no network, no root. Paths come from constants, never from archive entries.

Usage:
  install_archive.py install ARCHIVE --prefix DIR --bin-dir DIR [--replace]
  install_archive.py uninstall --prefix DIR --bin-dir DIR --name local-agent-minimal-... \
      [--purge-config --config-dir DIR]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
import tarfile
from pathlib import Path

# `python3 -I` drops the script directory from sys.path; the sibling module needs it.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import package_archive as pa  # noqa: E402

MANIFEST_NAME = "INSTALL_MANIFEST.json"
LINK_NAME = pa.BINARY_NAME
CONFIG_MARKER = "config.toml"
# Shared or system locations. Both the literal and the resolved form are refused, because
# on macOS /etc, /var and /tmp resolve to /private/...
SHARED_ROOTS = (
    "/", "/usr", "/bin", "/sbin", "/etc", "/var", "/tmp", "/opt", "/home", "/root", "/mnt", "/srv",
    "/private", "/private/etc", "/private/var", "/private/tmp", "/System", "/Library", "/Applications",
    "/Users", "/Volumes",
)


class InstallError(Exception):
    pass


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return a == b


def check_dir(path: Path, label: str) -> Path:
    """Resolve a directory and refuse shared locations, the home directory and its parents."""
    resolved = path.expanduser().resolve()
    home = Path.home().resolve()
    shared = {Path(root) for root in SHARED_ROOTS} | {Path(root).resolve() for root in SHARED_ROOTS}
    if resolved in shared or _same(resolved, home) or home.is_relative_to(resolved):
        raise InstallError(f"refusing {label} {resolved}: choose a dedicated directory")
    if any(_same(resolved, root) for root in shared if root.exists()):
        raise InstallError(f"refusing {label} {resolved}: choose a dedicated directory")
    return resolved


def _ours(link: Path, prefix: Path) -> bool:
    """True for a symlink that points at a zeroclaw binary inside one of our install dirs."""
    if not link.is_symlink():
        return False
    destination = (link.parent / os.readlink(link)).resolve(strict=False)
    return destination.name == pa.BINARY_NAME and destination.parent.parent == prefix and destination.parent.name.startswith("local-agent-minimal-")


def _owned_files(target: Path) -> list[str]:
    """The files our manifest lists for an install directory, or an error if it holds anything else.

    Uninstall and `--replace` both delete the directory, so both require that it is exactly what
    this installer wrote: a readable manifest, only known file names, and no extra entries.
    """
    manifest_path = target / MANIFEST_NAME
    if not manifest_path.is_file():
        raise InstallError(f"no install manifest at {manifest_path}; nothing was removed")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = [str(item) for item in manifest["files"]]
    except (ValueError, KeyError, TypeError) as error:
        raise InstallError(f"unreadable manifest {manifest_path}: {error}") from error
    unknown = sorted(set(files) - set(pa.EXPECTED_FILES))
    if unknown:
        raise InstallError(f"manifest lists files this installer never writes: {unknown}")
    # Names alone are not enough: a directory called like an installed file would survive the
    # unlink pass and leave a half-removed install, so every entry must be a file or a link.
    extra = sorted(
        entry.name
        for entry in target.iterdir()
        if entry.name not in {*files, MANIFEST_NAME} or not (entry.is_file() or entry.is_symlink())
    )
    if extra:
        raise InstallError(f"{target} still holds files that are not part of the install: {extra}; nothing was removed")
    return files


def _missing_dirs(path: Path) -> list[str]:
    """`path` and each of its ancestors that does not exist yet, deepest first."""
    missing: list[str] = []
    while not path.exists():
        missing.append(str(path))
        path = path.parent
    return missing


def _previous_created_dirs(target: Path) -> list[str]:
    """The directories an earlier install of this name created, so `--replace` does not forget them."""
    try:
        return [str(item) for item in json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8")).get("created_dirs", [])]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def _stage(data: bytes, stem: str, name_of_archive: str, stage: Path, link: Path, created_dirs: list[str]) -> None:
    stage.mkdir(parents=True)
    written: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for name in pa.EXPECTED_FILES:
            try:
                handle = tar.extractfile(f"{stem}/{name}")
            except KeyError as error:
                raise InstallError(f"{name} is missing from the archive") from error
            if handle is None:
                raise InstallError(f"cannot read {name} from the archive")
            destination = stage / name
            destination.write_bytes(handle.read())
            destination.chmod(0o755 if name == pa.BINARY_NAME else 0o644)
            written.append(name)
    manifest = {"archive": name_of_archive, "files": sorted(written), "link": str(link), "created_dirs": created_dirs}
    (stage / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def install(archive: Path, prefix: Path, bin_dir: Path, replace: bool = False) -> dict[str, object]:
    # Verify and stage the same in-memory bytes, so a swapped file cannot be installed unverified.
    data = archive.read_bytes()
    try:
        pa.verify_bytes(data, archive.name, archive.parent / "SHA256SUMS")
    except pa.ArchiveError as error:
        raise InstallError(f"archive is not valid: {error}") from error
    prefix, bin_dir = check_dir(prefix, "--prefix"), check_dir(bin_dir, "--bin-dir")
    stem = archive.name.removesuffix(".tar.gz")
    target = prefix / stem
    link = bin_dir / LINK_NAME
    if target.is_symlink():
        raise InstallError(f"{target} is a symlink; not following it")
    if target.exists() and not replace:
        raise InstallError(f"{target} already exists; uninstall it or pass --replace")
    if target.exists():
        _owned_files(target)  # --replace only ever replaces a directory this installer wrote
    if (link.exists() or link.is_symlink()) and not _ours(link, prefix):
        raise InstallError(f"{link} exists and is not a Local Agent link; not overwriting it")
    created_dirs = [*_previous_created_dirs(target), *_missing_dirs(prefix), *_missing_dirs(bin_dir)] if target.exists() else [*_missing_dirs(prefix), *_missing_dirs(bin_dir)]
    pid = os.getpid()
    stage = prefix / f".{stem}.staging-{pid}"
    old = prefix / f".{stem}.old-{pid}"
    pending_link = bin_dir / f".{LINK_NAME}.new-{pid}"
    swapped = False
    try:
        bin_dir.mkdir(parents=True, exist_ok=True)
        _stage(data, stem, archive.name, stage, link, sorted(set(created_dirs), key=len, reverse=True))
        if target.exists():
            os.rename(target, old)
        swapped = True  # set first: a failure between the rename and the flag must still roll back
        os.rename(stage, target)
        pending_link.symlink_to(target / pa.BINARY_NAME)
        os.replace(pending_link, link)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        if pending_link.is_symlink():
            pending_link.unlink()
        if swapped:
            shutil.rmtree(target, ignore_errors=True)
        if old.exists():
            os.rename(old, target)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return {"installed": str(target), "binary": str(target / pa.BINARY_NAME), "link": str(link)}


def uninstall(
    prefix: Path, bin_dir: Path, name: str, purge_config: bool = False, config_dir: Path | None = None
) -> dict[str, object]:
    prefix, bin_dir = check_dir(prefix, "--prefix"), check_dir(bin_dir, "--bin-dir")
    if "/" in name or name in {"", ".", ".."}:
        raise InstallError(f"invalid --name: {name!r}")
    config: Path | None = None
    if purge_config:
        if config_dir is None:
            raise InstallError("--purge-config needs an explicit --config-dir")
        config = check_dir(config_dir, "--config-dir")
        if config_dir.is_symlink():
            raise InstallError(f"--config-dir {config_dir} is a symlink; not following it")
        if not (config / CONFIG_MARKER).is_file():
            raise InstallError(f"--config-dir {config} has no {CONFIG_MARKER}; not a Local Agent config directory")
        if config in (prefix, bin_dir) or prefix.is_relative_to(config) or bin_dir.is_relative_to(config):
            raise InstallError("--config-dir must not contain the install prefix or bin directory")
    target = prefix / name
    if target.is_symlink():
        raise InstallError(f"{target} is a symlink; not following it")
    files = _owned_files(target)  # refuses before anything is deleted
    created_dirs = _previous_created_dirs(target)
    removed: list[str] = []
    for item in [*files, MANIFEST_NAME]:
        path = target / item
        if path.is_file() or path.is_symlink():
            path.unlink()
            removed.append(item)
    try:
        target.rmdir()
    except OSError as error:
        raise InstallError(f"{target} still holds files that are not part of the install: {error}") from error
    link = bin_dir / LINK_NAME
    link_removed = False
    if link.is_symlink() and (link.parent / os.readlink(link)).resolve(strict=False).parent == target:
        link.unlink()
        link_removed = True
    # Remove only directories this installer created, and only while they are empty: rmdir never
    # deletes content, so a directory the user has since filled is left alone.
    for created in created_dirs:
        directory = Path(created)
        if directory.is_dir() and not directory.is_symlink() and directory in (prefix, bin_dir, *prefix.parents, *bin_dir.parents):
            try:
                directory.rmdir()
            except OSError:
                pass
    config_removed = False
    if config is not None and config.is_dir():
        shutil.rmtree(config)
        config_removed = True
    return {"removed": removed, "link_removed": link_removed, "config_removed": config_removed}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("install")
    add.add_argument("archive", type=Path)
    add.add_argument("--prefix", type=Path, required=True)
    add.add_argument("--bin-dir", type=Path, required=True)
    add.add_argument("--replace", action="store_true")
    remove = sub.add_parser("uninstall")
    remove.add_argument("--prefix", type=Path, required=True)
    remove.add_argument("--bin-dir", type=Path, required=True)
    remove.add_argument("--name", required=True, help="the installed directory, e.g. local-agent-minimal-MVP-6.0-aarch64-apple-darwin")
    remove.add_argument("--purge-config", action="store_true")
    remove.add_argument("--config-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "install":
            result = install(args.archive, args.prefix, args.bin_dir, args.replace)
        else:
            result = uninstall(args.prefix, args.bin_dir, args.name, args.purge_config, args.config_dir)
    except (InstallError, pa.ArchiveError, OSError, tarfile.TarError) as error:
        print(f"install_archive: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
