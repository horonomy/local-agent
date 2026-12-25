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

import hashlib
import json
import re
from pathlib import Path

PROFILE_A_FEATURES = "local-agent-minimal"
RELEASE_PROFILE = "dist"
MANIFEST_NAME = "docs-manifest.json"
SCHEMA = 1
SHA1_HEX = re.compile(r"[0-9a-f]{40}")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
DOCUMENTS = ("SBOM.cdx.json", "THIRD_PARTY_LICENSES.md")


class PreflightError(Exception):
    pass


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
    """Raise PreflightError unless docs, binary evidence and the caller's expectations all agree on profile A."""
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
            path = generated_dir / name
            if not path.is_file():
                problems.append(f"{name} is missing from {generated_dir}")
            elif sha256_bytes(path.read_bytes()) != documents[name]:
                problems.append(f"{name} does not match the digest in the docs manifest")
    try:
        binary_digest = _require("build evidence", evidence, "binary_sha256", SHA256_HEX)
        if not binary.is_file():
            problems.append(f"binary not found: {binary}")
        elif sha256_bytes(binary.read_bytes()) != binary_digest:
            problems.append("the binary does not match build evidence.binary_sha256")
    except PreflightError as error:
        problems.append(str(error))
    if problems:
        raise PreflightError("candidate preflight failed: " + "; ".join(problems))
    return {"source_sha": expected_source_sha, "target": target, "features": PROFILE_A_FEATURES}
