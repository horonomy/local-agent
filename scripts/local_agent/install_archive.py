#!/usr/bin/env python3
"""Install and uninstall a verified Local Agent release archive (HORO-2411).

`install` first runs the same verification as `package_archive.py verify`, then writes the
archive's five files into `<prefix>/<archive name>/` and links `<bin-dir>/zeroclaw` to the
binary. An `INSTALL_MANIFEST.json` records exactly what was written. `uninstall` removes only
what that manifest lists. Your configuration directory is left alone unless you pass
`--purge-config` together with an explicit `--config-dir`.

Local only: no network, no root. Paths come from constants, never from archive entries.

Usage:
  install_archive.py install ARCHIVE --prefix DIR --bin-dir DIR [--replace]
  install_archive.py uninstall --prefix DIR --bin-dir DIR --name local-agent-minimal-... \
      [--purge-config --config-dir DIR]
"""

from __future__ import annotations

import argparse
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
FORBIDDEN_ROOTS = (Path("/"), Path("/usr"), Path("/bin"), Path("/etc"), Path("/System"), Path("/Library"))


class InstallError(Exception):
    pass


def check_dir(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if resolved in FORBIDDEN_ROOTS or resolved == Path.home().resolve():
        raise InstallError(f"refusing {label} {resolved}: choose a dedicated directory")
    return resolved


def install(archive: Path, prefix: Path, bin_dir: Path, replace: bool = False) -> dict[str, object]:
    try:
        pa.verify(archive)
    except pa.ArchiveError as error:
        raise InstallError(f"archive is not valid: {error}") from error
    prefix, bin_dir = check_dir(prefix, "--prefix"), check_dir(bin_dir, "--bin-dir")
    stem = archive.name.removesuffix(".tar.gz")
    target = prefix / stem
    link = bin_dir / LINK_NAME
    if target.exists():
        if not replace:
            raise InstallError(f"{target} already exists; uninstall it or pass --replace")
        uninstall(prefix, bin_dir, stem)
    if link.exists() or link.is_symlink():
        if not (link.is_symlink() and Path(os.readlink(link)).parent.parent == prefix):
            raise InstallError(f"{link} exists and is not a Local Agent link; not overwriting it")
        link.unlink()
    written: list[str] = []
    target.mkdir(parents=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for name in pa.EXPECTED_FILES:
                handle = tar.extractfile(f"{stem}/{name}")
                if handle is None:
                    raise InstallError(f"cannot read {name} from the archive")
                destination = target / name
                destination.write_bytes(handle.read())
                destination.chmod(0o755 if name == pa.BINARY_NAME else 0o644)
                written.append(name)
        link.symlink_to(target / pa.BINARY_NAME)
        manifest = {"archive": archive.name, "files": sorted(written), "link": str(link)}
        (target / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        if link.is_symlink():
            link.unlink()
        raise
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
    target = prefix / name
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
    if link.is_symlink() and Path(os.readlink(link)).parent == target:
        link.unlink()
        link_removed = True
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
