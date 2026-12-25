"""Tests for the RC11-A candidate preflight (HORO-2412).

Every case builds its own fixture in a new directory that is kept afterwards; nothing is deleted.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import package_archive as pa
import release_inputs as ri

SHA = "a" * 40
OTHER_SHA = "b" * 40
TARGET = "aarch64-apple-darwin"
LOCK = b"lock contents"


class Candidate:
    """One generated-docs directory, one build-evidence file and one binary, all consistent unless overridden."""

    def __init__(self, manifest: dict | None = None, evidence: dict | None = None, binary: bytes = b"binary") -> None:
        self.root = Path(tempfile.mkdtemp(prefix="local-agent-preflight-"))
        self.docs = self.root / "run-docs"
        self.docs.mkdir()
        self.sbom = b'{"bomFormat": "CycloneDX"}\n'
        self.licences = b"licences\n"
        (self.docs / "SBOM.cdx.json").write_bytes(self.sbom)
        (self.docs / "THIRD_PARTY_LICENSES.md").write_bytes(self.licences)
        self.binary = self.root / "zeroclaw"
        self.binary.write_bytes(binary)
        base = {
            "schema": 1,
            "source_sha": SHA,
            "tracked_dirty": False,
            "target": TARGET,
            "features": ri.PROFILE_A_FEATURES,
            "cargo_lock_sha256": ri.sha256_bytes(LOCK),
        }
        manifest_doc = {
            **base,
            "documents": {"SBOM.cdx.json": ri.sha256_bytes(self.sbom), "THIRD_PARTY_LICENSES.md": ri.sha256_bytes(self.licences)},
            **(manifest or {}),
        }
        evidence_doc = {**base, "profile": "dist", "binary_sha256": ri.sha256_bytes(b"binary"), **(evidence or {})}
        (self.docs / ri.MANIFEST_NAME).write_text(json.dumps(manifest_doc), encoding="utf-8")
        self.evidence = self.root / "build-evidence.json"
        self.evidence.write_text(json.dumps(evidence_doc), encoding="utf-8")

    def check(self, target: str = TARGET, expected: str = SHA) -> dict[str, str]:
        return ri.check_candidate(self.docs, self.evidence, self.binary, target, expected)


class Preflight(unittest.TestCase):
    def rejects(self, candidate: Candidate, needle: str, **kwargs: str) -> None:
        with self.assertRaises(ri.PreflightError) as caught:
            candidate.check(**kwargs)
        self.assertIn(needle, str(caught.exception))

    def test_a_matching_profile_a_candidate_passes(self) -> None:
        self.assertEqual(Candidate().check(), {"source_sha": SHA, "target": TARGET, "features": "local-agent-minimal"})

    def test_b_features_in_docs_and_build_are_rejected_even_when_they_agree(self) -> None:
        b = "local-agent-minimal,local-browser,local-desktop"
        self.rejects(Candidate({"features": b}, {"features": b}), "features is")

    def test_docs_for_a_with_a_b_binary_are_rejected(self) -> None:
        self.rejects(Candidate(evidence={"features": "local-agent-minimal,local-browser,local-desktop"}), "features differs")

    def test_b_docs_with_an_a_binary_are_rejected(self) -> None:
        self.rejects(Candidate({"features": "local-agent-minimal,local-browser,local-desktop"}), "features differs")

    def test_stale_docs_from_another_commit_are_rejected(self) -> None:
        self.rejects(Candidate({"source_sha": OTHER_SHA}), "source_sha differs")

    def test_a_binary_built_from_another_commit_is_rejected(self) -> None:
        self.rejects(Candidate(evidence={"source_sha": OTHER_SHA}), "source_sha differs")

    def test_consistent_but_stale_evidence_fails_the_callers_expected_commit(self) -> None:
        self.rejects(Candidate({"source_sha": OTHER_SHA}, {"source_sha": OTHER_SHA}), "source_sha is")

    def test_an_abbreviated_expected_commit_is_rejected(self) -> None:
        self.rejects(Candidate(), "40-character", expected=SHA[:12])

    def test_a_different_target_is_rejected(self) -> None:
        self.rejects(Candidate({"target": "x86_64-unknown-linux-gnu"}), "target differs")
        self.rejects(Candidate(), "target is", target="x86_64-unknown-linux-gnu")

    def test_a_different_lockfile_is_rejected(self) -> None:
        self.rejects(Candidate(evidence={"cargo_lock_sha256": ri.sha256_bytes(b"other")}), "cargo_lock_sha256 differs")

    def test_a_dirty_tracked_tree_is_rejected_on_either_side(self) -> None:
        self.rejects(Candidate({"tracked_dirty": True}), "docs manifest.tracked_dirty")
        self.rejects(Candidate(evidence={"tracked_dirty": True}), "build evidence.tracked_dirty")
        self.rejects(Candidate(evidence={"tracked_dirty": None}), "build evidence.tracked_dirty")

    def test_documents_changed_after_generation_are_rejected(self) -> None:
        candidate = Candidate()
        (candidate.docs / "THIRD_PARTY_LICENSES.md").write_bytes(b"edited\n")
        self.rejects(candidate, "THIRD_PARTY_LICENSES.md does not match")

    def test_a_manifest_that_omits_a_document_is_rejected(self) -> None:
        self.rejects(Candidate({"documents": {"SBOM.cdx.json": ri.sha256_bytes(b"x")}}), "must list exactly")

    def test_a_binary_that_is_not_the_one_built_is_rejected(self) -> None:
        self.rejects(Candidate(binary=b"a different binary"), "binary does not match")

    def test_a_non_release_profile_is_rejected(self) -> None:
        self.rejects(Candidate(evidence={"profile": "dev"}), "profile is")

    def test_missing_fields_fail_closed(self) -> None:
        candidate = Candidate()
        manifest = json.loads((candidate.docs / ri.MANIFEST_NAME).read_text(encoding="utf-8"))
        del manifest["features"]
        (candidate.docs / ri.MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
        self.rejects(candidate, "features is missing")

    def test_a_missing_manifest_or_evidence_file_is_rejected(self) -> None:
        empty = Path(tempfile.mkdtemp(prefix="local-agent-preflight-"))
        candidate = Candidate()
        with self.assertRaises(ri.PreflightError):
            ri.check_candidate(empty, candidate.evidence, candidate.binary, TARGET, SHA)
        with self.assertRaises(ri.PreflightError):
            ri.check_candidate(candidate.docs, empty / "absent.json", candidate.binary, TARGET, SHA)

    def test_a_wrong_schema_is_rejected(self) -> None:
        self.rejects(Candidate({"schema": 2}), "schema")

    def test_the_generator_manifest_has_the_fields_the_check_reads(self) -> None:
        text = ri.docs_manifest(SHA, False, TARGET, ri.PROFILE_A_FEATURES, LOCK, {"SBOM.cdx.json": "0" * 64, "THIRD_PARTY_LICENSES.md": "1" * 64})
        document = json.loads(text)
        self.assertEqual(document["source_sha"], SHA)
        self.assertEqual(document["cargo_lock_sha256"], ri.sha256_bytes(LOCK))
        self.assertIs(document["tracked_dirty"], False)


class PackagerWiring(unittest.TestCase):
    def build(self, candidate: Candidate, **kwargs: object) -> dict[str, str]:
        out = Path(tempfile.mkdtemp(prefix="local-agent-preflight-out-"))
        return pa.build(
            candidate.binary, "MVP-6.0", TARGET, out, generated_dir=candidate.docs, allow_builder_paths=True,
            build_evidence=candidate.evidence, source_sha=kwargs.get("source_sha", SHA), **{k: v for k, v in kwargs.items() if k != "source_sha"},
        )

    def test_a_matching_candidate_is_packaged(self) -> None:
        result = self.build(Candidate())
        self.assertEqual(result["binary_sha256"], ri.sha256_bytes(b"binary"))

    def test_a_mismatched_candidate_is_not_packaged(self) -> None:
        with self.assertRaises(pa.ArchiveError) as caught:
            self.build(Candidate(evidence={"features": "local-agent-minimal,local-browser,local-desktop"}))
        self.assertIn("candidate preflight failed", str(caught.exception))

    def test_stale_expected_commit_is_not_packaged(self) -> None:
        with self.assertRaises(pa.ArchiveError):
            self.build(Candidate(), source_sha=OTHER_SHA)

    def test_evidence_without_the_expected_commit_is_refused(self) -> None:
        candidate = Candidate()
        with self.assertRaises(pa.ArchiveError):
            pa.build(candidate.binary, "MVP-6.0", TARGET, Path(tempfile.mkdtemp(prefix="local-agent-preflight-out-")),
                     generated_dir=candidate.docs, allow_builder_paths=True, build_evidence=candidate.evidence)


if __name__ == "__main__":
    unittest.main()
