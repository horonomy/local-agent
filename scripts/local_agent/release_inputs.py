#!/usr/bin/env python3
"""Offline preflight that binds the release documents to the binary build evidence (HORO-2412).

`generate_release_docs.py --retain` writes `docs-manifest.json` next to the documents it
produces: the source commit, target, feature list, Cargo.lock digest and the digest of each
document. The build step records the same facts about the binary in a pinned build-evidence
file. `check_candidate` refuses to let `package_archive.py build` pair them unless both
describe the same RC11-A candidate: profile A only (`local-agent-minimal`), the commit the
caller expects, the same target and lockfile, a clean tracked tree, the documents exactly as
generated and the binary exactly as built. It fails closed: a missing or malformed field is a
mismatch. Nothing is executed, written or deleted.

Build evidence (JSON, written by the candidate build):
  {"schema": 1, "source_sha": "<40 hex>", "target": "...", "features": "local-agent-minimal",
   "profile": "dist", "cargo_lock_sha256": "<hex>", "tracked_dirty": false, "binary_sha256": "<hex>"}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROFILE_A_FEATURES = "local-agent-minimal"
RELEASE_PROFILE = "dist"
MANIFEST_NAME = "docs-manifest.json"
SCHEMA = 1
SHA1_HEX = re.compile(r"[0-9a-f]{40}")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
DOCUMENTS = ("SBOM.cdx.json", "THIRD_PARTY_LICENSES.md")
BUILD_EVIDENCE_NAME = "build-evidence.json"
# Earlier archives (MVP 1.0 to 5.x) were packaged before the preflight existed and stay supported without it.
HISTORICAL_VERSION = re.compile(r"MVP-[1-5]\.\d+")


class PreflightError(Exception):
    pass


def preflight_required(version: str) -> bool:
    """MVP 6.0 and every later or unrecognised version needs the preflight; only MVP 1.0 to 5.x skip it."""
    return HISTORICAL_VERSION.fullmatch(version) is None


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=root, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise PreflightError(f"git {args[0]} failed in {root}: {error}") from error


def source_state(root: Path) -> tuple[str, bool, bytes]:
    """The checkout's commit, whether any tracked file differs from it (no index lock is taken) and Cargo.lock."""
    sha = _git(root, "rev-parse", "HEAD").strip()
    dirty = bool(_git(root, "status", "--porcelain", "--untracked-files=no").strip())
    return sha, dirty, (root / "Cargo.lock").read_bytes()


def build_evidence(root: Path, binary: Path, target: str, features: str, profile: str = RELEASE_PROFILE) -> str:
    """The evidence text the candidate build step records about the binary it just produced.

    It states the recipe inputs of that build (checkout commit and lockfile, target, features, profile) and the
    digest of the binary; it does not prove the compiler flags, so the build step must pass the flags it used.
    """
    sha, dirty, lock = source_state(root)
    return json.dumps(
        {
            "schema": SCHEMA,
            "source_sha": sha,
            "tracked_dirty": dirty,
            "target": target,
            "features": features,
            "profile": profile,
            "cargo_lock_sha256": sha256_bytes(lock),
            "binary_sha256": sha256_bytes(binary.read_bytes()),
        },
        indent=2,
        sort_keys=True,
    ) + "\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def docs_manifest(source_sha: str, tracked_dirty: bool, target: str, features: str, lock: bytes, documents: dict[str, str]) -> str:
    """The manifest text the generator writes beside the documents."""
    return json.dumps(
        {
            "schema": SCHEMA,
            "source_sha": source_sha,
            "tracked_dirty": tracked_dirty,
            "target": target,
            "features": features,
            "cargo_lock_sha256": sha256_bytes(lock),
            "documents": documents,
        },
        indent=2,
        sort_keys=True,
    ) + "\n"


def _load(path: Path, label: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PreflightError(f"{label} unreadable: {path}: {error}") from error
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise PreflightError(f"{label} is not a schema {SCHEMA} object: {path}")
    return value


def _require(label: str, document: dict, key: str, pattern: re.Pattern[str] | None = None) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value or (pattern is not None and pattern.fullmatch(value) is None):
        raise PreflightError(f"{label}.{key} is missing or malformed")
    return value


def check_candidate(
    generated_dir: Path,
    build_evidence: Path,
    binary: Path,
    target: str,
    expected_source_sha: str,
) -> dict[str, str]:
    """Read each input once and check those bytes; see check_candidate_bytes for the rules."""
    try:
        docs = {name: (generated_dir / name).read_bytes() for name in DOCUMENTS if (generated_dir / name).is_file()}
        data = binary.read_bytes() if binary.is_file() else None
    except OSError as error:
        raise PreflightError(f"candidate input unreadable: {error}") from error
    return check_candidate_bytes(generated_dir, build_evidence, data, docs, target, expected_source_sha)


def check_candidate_bytes(
    generated_dir: Path,
    build_evidence: Path,
    binary_bytes: bytes | None,
    documents_bytes: dict[str, bytes],
    target: str,
    expected_source_sha: str,
) -> dict[str, str]:
    """Raise PreflightError unless docs, binary evidence and the caller's expectations all agree on profile A.

    The documents and the binary are given as the exact bytes the caller will archive, so what is
    checked is what is packed; the manifest and evidence files are read once here.
    """
    if SHA1_HEX.fullmatch(expected_source_sha) is None:
        raise PreflightError("expected source sha must be a full 40-character lowercase commit id")
    manifest = _load(generated_dir / MANIFEST_NAME, "docs manifest")
    evidence = _load(build_evidence, "build evidence")
    problems: list[str] = []

    def same(field: str, pattern: re.Pattern[str] | None = None, wanted: str | None = None) -> None:
        try:
            docs_value = _require("docs manifest", manifest, field, pattern)
            built_value = _require("build evidence", evidence, field, pattern)
        except PreflightError as error:
            problems.append(str(error))
            return
        if docs_value != built_value:
            problems.append(f"{field} differs: docs {docs_value!r} vs build {built_value!r}")
        elif wanted is not None and docs_value != wanted:
            problems.append(f"{field} is {docs_value!r}, expected {wanted!r}")

    same("source_sha", SHA1_HEX, expected_source_sha)
    same("target", None, target)
    same("features", None, PROFILE_A_FEATURES)
    same("cargo_lock_sha256", SHA256_HEX)
    for label, document in (("docs manifest", manifest), ("build evidence", evidence)):
        if document.get("tracked_dirty") is not False:
            problems.append(f"{label}.tracked_dirty is not false")
    if evidence.get("profile") != RELEASE_PROFILE:
        problems.append(f"build evidence.profile is {evidence.get('profile')!r}, expected {RELEASE_PROFILE!r}")
    documents = manifest.get("documents")
    if not isinstance(documents, dict) or set(documents) != set(DOCUMENTS):
        problems.append(f"docs manifest.documents must list exactly {sorted(DOCUMENTS)}")
    else:
        for name in DOCUMENTS:
            if name not in documents_bytes:
                problems.append(f"{name} is missing from {generated_dir}")
            elif sha256_bytes(documents_bytes[name]) != documents[name]:
                problems.append(f"{name} does not match the digest in the docs manifest")
    try:
        binary_digest = _require("build evidence", evidence, "binary_sha256", SHA256_HEX)
        if binary_bytes is None:
            problems.append("binary not found")
        elif sha256_bytes(binary_bytes) != binary_digest:
            problems.append("the binary does not match build evidence.binary_sha256")
    except PreflightError as error:
        problems.append(str(error))
    if problems:
        raise PreflightError("candidate preflight failed: " + "; ".join(problems))
    return {"source_sha": expected_source_sha, "target": target, "features": PROFILE_A_FEATURES}



def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record-build", help="write build evidence for the binary just built, into a fresh private directory")
    record.add_argument("--binary", type=Path, required=True)
    record.add_argument("--target", required=True)
    record.add_argument("--features", default=PROFILE_A_FEATURES, help="the feature list the build used")
    record.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2], help="the checkout the binary was built from")
    record.add_argument("--out-dir", type=Path, required=True, help="a fresh private evidence-* directory is created under it")
    args = parser.parse_args()
    try:
        text = build_evidence(args.root, args.binary, args.target, args.features)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix="evidence-", dir=args.out_dir))
        with open(run / BUILD_EVIDENCE_NAME, "x", encoding="utf-8") as handle:
            handle.write(text)
    except (PreflightError, OSError) as error:
        print(f"release_inputs: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"build_evidence": str(run / BUILD_EVIDENCE_NAME)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
