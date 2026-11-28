#!/usr/bin/env python3
"""Generate the SBOM and the third-party licence bundle for the release archive (HORO-2412).

Both cover the `local-agent-minimal` profile only (`--no-default-features --features
local-agent-minimal`) for one target, not the whole workspace. They are written to
`--out-dir` as `SBOM.cdx.json` (CycloneDX 1.5) and `THIRD_PARTY_LICENSES.md`, the names
`package_archive.py build --generated-dir` expects.

The SBOM is made reproducible: the checkout path is removed from references, the timestamp is
fixed and the serial number is derived from the content, so two runs on the same lockfile give
the same bytes. Generation fails on a licence outside `dist/about.toml`'s accepted list.

Local only: it runs `cargo cyclonedx` and `cargo about` against the lockfile and never
uploads anything. Both tools must already be installed.

Usage:
  generate_release_docs.py --out-dir DIR [--target aarch64-apple-darwin]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROFILE_FLAGS = ("--no-default-features", "--features", "local-agent-minimal")
SBOM_NAME = "SBOM.cdx.json"
LICENCES_NAME = "THIRD_PARTY_LICENSES.md"
TEMP_STEM = "sbom-release-tmp"
FIXED_TIMESTAMP = "1970-01-01T00:00:00.000000000Z"


class GenerateError(Exception):
    pass


def normalise_sbom(raw: str, root: Path) -> str:
    """Remove the build host's paths and per-run values; the result depends only on the lockfile."""
    prefixes = {str(root), root.as_uri()}
    for prefix in sorted(prefixes, key=len, reverse=True):
        raw = raw.replace(prefix, ".")
    document = json.loads(raw)
    document["metadata"]["timestamp"] = FIXED_TIMESTAMP
    document.pop("serialNumber", None)
    body = json.dumps(document, indent=2, sort_keys=True)
    serial = uuid.UUID(hashlib.sha256(body.encode()).hexdigest()[:32])
    document["serialNumber"] = f"urn:uuid:{serial}"
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _run(argv: list[str], root: Path) -> None:
    try:
        subprocess.run(argv, cwd=root, check=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError as error:
        raise GenerateError(f"{argv[0]} is not installed: {error}") from error
    except subprocess.CalledProcessError as error:
        raise GenerateError(f"{' '.join(argv[:3])} failed with exit code {error.returncode}") from error


def _workspace_dirs(root: Path) -> list[Path]:
    result = subprocess.run(
        ["cargo", "metadata", "--no-deps", "--format-version", "1", "--locked"],
        cwd=root, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    return [Path(pkg["manifest_path"]).parent for pkg in json.loads(result.stdout)["packages"]]


def generate(out_dir: Path, target: str, root: Path = ROOT) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    workspace = _workspace_dirs(root)
    scratch = [directory / f"{TEMP_STEM}.json" for directory in workspace]
    for path in scratch:
        if path.exists():
            raise GenerateError(f"{path} already exists; remove it and retry")
    try:
        # cyclonedx writes one file per workspace crate; only the root one is the SBOM.
        _run(
            ["cargo", "cyclonedx", "--format", "json", *PROFILE_FLAGS, "--target", target,
             "--spec-version", "1.5", "--no-build-deps", "--override-filename", TEMP_STEM,
             "--manifest-path", str(root / "Cargo.toml")],
            root,
        )
        sbom = normalise_sbom((root / f"{TEMP_STEM}.json").read_text(encoding="utf-8"), root)
    finally:
        for path in scratch:
            path.unlink(missing_ok=True)
    (out_dir / SBOM_NAME).write_text(sbom, encoding="utf-8")
    _run(
        ["cargo", "about", "generate", "--locked", "--fail", "-c", "dist/about.toml", *PROFILE_FLAGS,
         "--target", target, "-o", str(out_dir / LICENCES_NAME), "dist/about.hbs"],
        root,
    )
    return {
        name: hashlib.sha256((out_dir / name).read_bytes()).hexdigest() for name in (SBOM_NAME, LICENCES_NAME)
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--target", default="aarch64-apple-darwin")
    args = parser.parse_args()
    try:
        result = generate(args.out_dir.resolve(), args.target)
    except (GenerateError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"generate_release_docs: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
