#!/usr/bin/env python3
"""Generate the SBOM and the third-party licence bundle for the release archive (HORO-2412).

Both cover one shipped feature list only (default `--no-default-features --features
local-agent-minimal`, profile A, the MVP 6.0 Local Agent distribution; pass `--features
local-agent-minimal,local-browser,local-desktop` for the deferred B feature set) for one target, not the whole workspace. They are written to
`--out-dir` as `SBOM.cdx.json` (CycloneDX 1.5) and `THIRD_PARTY_LICENSES.md`, the names
`package_archive.py build --generated-dir` expects.

cargo-cyclonedx resolves features across the whole workspace, so its output is filtered to the
crates `cargo tree` resolves for the profile (normal dependencies, the same target); the
`zeroclaw-acp-bridge` binary, which the archive does not ship, is dropped. The SBOM is made reproducible: the checkout path is removed from references, the timestamp is
fixed and the serial number is derived from the content, so two runs on the same lockfile give
the same bytes. Generation fails on a licence outside `dist/about.toml`'s accepted list.

Local only: it runs `cargo cyclonedx` and `cargo about` against the lockfile and never
uploads anything. Both tools must already be installed.

With `--retain` it also writes `docs-manifest.json` (commit, target, features, lockfile and document
digests) beside the documents; `release_inputs.py record-build` writes the matching build evidence and
`package_archive.py build` refuses an MVP 6.0 or later archive unless the two agree.

Usage:
  generate_release_docs.py --out-dir DIR [--target aarch64-apple-darwin] [--features LIST] [--retain]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import release_inputs

ROOT = Path(__file__).resolve().parents[2]
# The MVP-6.0 distribution is profile A, the base profile alone. The MVP-4.0/5.0 archives and the
# MVP-6.0 RC7-RC10 candidates were built with the deferred B feature set (base profile plus
# local-browser and local-desktop); pass that list to --features to regenerate their documents.
DEFAULT_FEATURES = "local-agent-minimal"


def profile_flags(features: str) -> tuple[str, ...]:
    return ("--no-default-features", "--features", features)
SBOM_NAME = "SBOM.cdx.json"
LICENCES_NAME = "THIRD_PARTY_LICENSES.md"
TEMP_STEM = "sbom-release-tmp"
FIXED_TIMESTAMP = "1970-01-01T00:00:00.000000000Z"


class GenerateError(Exception):
    pass


def normalise_sbom(raw: str, root: Path, crates: set[tuple[str, str]] | None = None) -> str:
    """Remove the build host's paths and per-run values; the result depends only on the lockfile."""
    prefixes = {str(root), root.as_uri()}
    for prefix in sorted(prefixes, key=len, reverse=True):
        raw = raw.replace(prefix, ".")
    document = json.loads(raw)
    if crates is not None:
        document = filter_to_profile(document, crates)
    document["metadata"]["timestamp"] = FIXED_TIMESTAMP
    document.pop("serialNumber", None)
    body = json.dumps(document, indent=2, sort_keys=True)
    serial = uuid.UUID(hashlib.sha256(body.encode()).hexdigest()[:32])
    document["serialNumber"] = f"urn:uuid:{serial}"
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _capture(argv: list[str], root: Path) -> str:
    try:
        result = subprocess.run(argv, cwd=root, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError as error:
        raise GenerateError(f"{argv[0]} is not installed: {error}") from error
    except subprocess.CalledProcessError as error:
        raise GenerateError(f"{' '.join(argv[:3])} failed with exit code {error.returncode}: {error.stderr.strip()[-400:]}") from error
    return result.stdout


source_state = release_inputs.source_state


def check_lockfile(root: Path, target: str, features: str = DEFAULT_FEATURES) -> None:
    """Lockfile gate: cargo-cyclonedx has no --locked and could otherwise rewrite Cargo.lock."""
    _capture(["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target, *profile_flags(features)], root)


def profile_crates(root: Path, target: str, features: str = DEFAULT_FEATURES) -> set[tuple[str, str]]:
    """The (name, version) pairs `cargo tree` resolves for the minimal profile on one target."""
    output = _capture(
        ["cargo", "tree", "--locked", *profile_flags(features), "--target", target, "-e", "normal", "--prefix", "none",
         "--format", "{p}"],
        root,
    )
    pairs = {(m.group(1), m.group(2)) for m in re.finditer(r"^(\S+) v(\S+)", output, re.M)}
    if not pairs:
        raise GenerateError("cargo tree returned no crates for the profile")
    return pairs


def filter_to_profile(document: dict, crates: set[tuple[str, str]]) -> dict:
    """Keep only components the profile builds, the shipped binary, and the edges between them."""
    metadata = document["metadata"]["component"]
    shipped = [c for c in metadata.get("components", []) if not (c.get("type") == "application" and c["name"] != "zeroclaw")]
    metadata["components"] = shipped
    document["components"] = [c for c in document["components"] if (c["name"], c["version"]) in crates]
    refs = {c["bom-ref"] for c in document["components"]} | {metadata["bom-ref"], *(c["bom-ref"] for c in shipped)}
    document["dependencies"] = [
        {**d, "dependsOn": sorted(set(d.get("dependsOn", [])) & refs)} for d in document["dependencies"] if d["ref"] in refs
    ]
    return document


def _run(argv: list[str], root: Path) -> None:
    try:
        subprocess.run(argv, cwd=root, check=True, stdin=subprocess.DEVNULL)
    except FileNotFoundError as error:
        raise GenerateError(f"{argv[0]} is not installed: {error}") from error
    except subprocess.CalledProcessError as error:
        raise GenerateError(f"{' '.join(argv[:3])} failed with exit code {error.returncode}") from error


def _workspace_dirs(root: Path) -> list[Path]:
    output = _capture(["cargo", "metadata", "--no-deps", "--format-version", "1", "--locked"], root)
    return [Path(pkg["manifest_path"]).parent for pkg in json.loads(output)["packages"]]


def generate(
    out_dir: Path,
    target: str,
    root: Path = ROOT,
    features: str = DEFAULT_FEATURES,
    retain: bool = False,
) -> dict[str, str]:
    """Generate the SBOM and the licence document into out_dir.

    retain=True deletes and replaces nothing: both documents and docs-manifest.json are written (exclusively created) into a fresh
    private run directory under out_dir, any partial output stays there on failure, and the intermediate
    CycloneDX files stay in the checkout under their unique scratch names. A later run in the same checkout
    is refused until those files are dealt with by their owner.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    check_lockfile(root, target, features)
    source_sha, tracked_dirty, lock = source_state(root)
    crates = profile_crates(root, target, features)
    workspace = _workspace_dirs(root)
    scratch = [directory / f"{TEMP_STEM}.json" for directory in workspace]
    for path in scratch:
        if path.exists():
            raise GenerateError(f"{path} already exists; remove it and retry")
    target_dir = Path(tempfile.mkdtemp(prefix="run-", dir=out_dir)) if retain else out_dir
    pending = target_dir / (LICENCES_NAME if retain else f".{LICENCES_NAME}.tmp")
    try:
        # cyclonedx writes one file per workspace crate; only the root one is the SBOM.
        _run(
            ["cargo", "cyclonedx", "--format", "json", *profile_flags(features), "--target", target,
             "--spec-version", "1.5", "--no-build-deps", "--override-filename", TEMP_STEM,
             "--manifest-path", str(root / "Cargo.toml")],
            root,
        )
        sbom = normalise_sbom((root / f"{TEMP_STEM}.json").read_text(encoding="utf-8"), root, crates)
    finally:
        if not retain:
            for path in scratch:
                path.unlink(missing_ok=True)
    try:
        _run(
            ["cargo", "about", "generate", "--locked", "--fail", "-c", "dist/about.toml", *profile_flags(features),
             "--target", target, "-o", str(pending), "dist/about.hbs"],
            root,
        )
        if retain:
            with open(target_dir / SBOM_NAME, "x", encoding="utf-8") as handle:
                handle.write(sbom)
        else:
            # Both documents are replaced together, so a failure never leaves a new one beside a stale one.
            (out_dir / f".{SBOM_NAME}.tmp").write_text(sbom, encoding="utf-8")
            os.replace(out_dir / f".{SBOM_NAME}.tmp", out_dir / SBOM_NAME)
            os.replace(pending, out_dir / LICENCES_NAME)
    finally:
        if not retain:
            pending.unlink(missing_ok=True)
    result = {
        name: hashlib.sha256((target_dir / name).read_bytes()).hexdigest() for name in (SBOM_NAME, LICENCES_NAME)
    }
    if retain:
        # The manifest certifies the tuple read before generation, so refuse it if the checkout moved since.
        # The documents stay for inspection; this bounds the observed drift, it does not prove immutability.
        if source_state(root) != (source_sha, tracked_dirty, lock):
            raise GenerateError(
                f"source commit, tracked status or Cargo.lock changed during generation; "
                f"no manifest written, documents kept in {target_dir}"
            )
        # Binds the documents to the commit, target, features and lockfile they describe; package_archive
        # build checks it against the binary's build evidence (release_inputs.check_candidate).
        manifest = release_inputs.docs_manifest(source_sha, tracked_dirty, target, features, lock, dict(result))
        with open(target_dir / release_inputs.MANIFEST_NAME, "x", encoding="utf-8") as handle:
            handle.write(manifest)
        result["output_dir"] = str(target_dir)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--target", default="aarch64-apple-darwin")
    parser.add_argument(
        "--features",
        default=DEFAULT_FEATURES,
        help="Cargo feature list of the shipped build (default: profile A, the MVP 6.0 distribution)",
    )
    parser.add_argument(
        "--retain",
        action="store_true",
        help="Delete and replace nothing: write both documents into a fresh private run directory under --out-dir "
        "and leave the intermediate CycloneDX files in the checkout",
    )
    args = parser.parse_args()
    try:
        result = generate(
            args.out_dir.resolve(),
            args.target,
            features=args.features,
            retain=args.retain,
        )
    except (GenerateError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"generate_release_docs: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
