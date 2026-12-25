"""Tests for the RC11-A candidate preflight (HORO-2412).

Every case builds its own fixture in a new directory that is kept afterwards; nothing is deleted.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class VersionGate(unittest.TestCase):
    def plain_build(self, version: str) -> dict[str, str]:
        candidate = Candidate()
        return pa.build(
            candidate.binary, version, TARGET, Path(tempfile.mkdtemp(prefix="local-agent-preflight-out-")),
            generated_dir=candidate.docs, allow_builder_paths=True,
        )

    def test_mvp_6_0_without_the_evidence_is_refused_by_the_library_entry(self) -> None:
        with self.assertRaises(pa.ArchiveError) as caught:
            self.plain_build("MVP-6.0")
        self.assertIn("needs the candidate preflight", str(caught.exception))

    def test_later_and_unrecognised_versions_are_refused_without_the_evidence(self) -> None:
        for version in ("MVP-6.1", "MVP-7.0", "MVP-10.0", "candidate"):
            with self.subTest(version=version), self.assertRaises(pa.ArchiveError):
                self.plain_build(version)

    def test_the_supported_earlier_versions_still_package_without_the_evidence(self) -> None:
        for version in ("MVP-1.0", "MVP-4.0", "MVP-5.0", "MVP-5.1"):
            with self.subTest(version=version):
                self.assertEqual(self.plain_build(version)["binary_sha256"], ri.sha256_bytes(b"binary"))

    def test_the_cli_accepts_an_earlier_version_without_the_flags_and_refuses_mvp_6_0(self) -> None:
        candidate = Candidate()
        out = tempfile.mkdtemp(prefix="local-agent-preflight-out-")
        base = ["package_archive.py", "build", "--binary", str(candidate.binary), "--target", TARGET, "--out-dir", out,
                "--generated-dir", str(candidate.docs), "--allow-builder-paths"]
        with mock.patch.object(pa.sys, "argv", [*base, "--version", "MVP-5.0"]), mock.patch("builtins.print"):
            self.assertEqual(pa.main(), 0)
        with mock.patch.object(pa.sys, "argv", [*base, "--version", "MVP-6.0"]), mock.patch("builtins.print"), \
                mock.patch.object(pa.sys, "stderr"):
            self.assertEqual(pa.main(), 1)


class SnapshotIntegrity(unittest.TestCase):
    """What is checked is what is archived: each input is read once and a later change cannot reach the archive."""

    def build_with_mutation(self, candidate: Candidate, version: str, **kwargs: object) -> tuple[dict[str, str], dict[Path, int]]:
        original = Path.read_bytes
        watched = {candidate.binary, candidate.docs / "SBOM.cdx.json", candidate.docs / "THIRD_PARTY_LICENSES.md"}
        reads: dict[Path, int] = {}

        def read_then_change(path: Path) -> bytes:
            data = original(path)
            if path in watched:
                reads[path] = reads.get(path, 0) + 1
                path.write_bytes(b"CHANGED AFTER THE READ")  # overwrites in place; nothing is deleted
            return data

        out = Path(tempfile.mkdtemp(prefix="local-agent-snapshot-out-"))
        with mock.patch.object(Path, "read_bytes", read_then_change):
            result = pa.build(candidate.binary, version, TARGET, out, generated_dir=candidate.docs, allow_builder_paths=True, **kwargs)
        return result, reads

    def packed(self, result: dict[str, str], version: str) -> dict[str, bytes]:
        import tarfile

        stem = pa.archive_stem(version, TARGET)
        with tarfile.open(result["archive"], "r:gz") as tar:
            return {name.split("/", 1)[1]: tar.extractfile(name).read() for name in tar.getnames() if name != stem}

    def test_the_candidate_archive_holds_the_checked_bytes_and_returns_their_digest(self) -> None:
        candidate = Candidate()
        result, reads = self.build_with_mutation(candidate, "MVP-6.0", build_evidence=candidate.evidence, source_sha=SHA)
        packed = self.packed(result, "MVP-6.0")
        self.assertEqual(packed["zeroclaw"], b"binary")
        self.assertEqual(packed["SBOM.cdx.json"], candidate.sbom)
        self.assertEqual(packed["THIRD_PARTY_LICENSES.md"], candidate.licences)
        self.assertEqual(result["binary_sha256"], ri.sha256_bytes(b"binary"))
        self.assertEqual(pa.verify(Path(result["archive"]))["binary_sha256"], ri.sha256_bytes(b"binary"))
        self.assertEqual(set(reads.values()), {1}, reads)
        self.assertEqual(candidate.binary.read_bytes(), b"CHANGED AFTER THE READ")  # the mutation did happen

    def test_the_historical_entry_point_also_packs_one_consistent_snapshot(self) -> None:
        candidate = Candidate()
        result, reads = self.build_with_mutation(candidate, "MVP-5.0")
        packed = self.packed(result, "MVP-5.0")
        self.assertEqual(packed["zeroclaw"], b"binary")
        self.assertEqual(packed["SBOM.cdx.json"], candidate.sbom)
        self.assertEqual(result["binary_sha256"], ri.sha256_bytes(b"binary"))
        self.assertEqual(set(reads.values()), {1}, reads)

    def test_a_binary_changed_before_the_read_is_still_rejected_by_the_evidence(self) -> None:
        candidate = Candidate()
        candidate.binary.write_bytes(b"changed before packing")
        with self.assertRaises(pa.ArchiveError) as caught:
            pa.build(candidate.binary, "MVP-6.0", TARGET, Path(tempfile.mkdtemp(prefix="local-agent-snapshot-out-")),
                     generated_dir=candidate.docs, allow_builder_paths=True, build_evidence=candidate.evidence, source_sha=SHA)
        self.assertIn("binary does not match", str(caught.exception))

    def test_the_builder_path_scan_runs_on_the_archived_bytes(self) -> None:
        candidate = Candidate(binary=b"panic at /home/builder/src/x.rs")
        with self.assertRaises(pa.ArchiveError) as caught:
            pa.build(candidate.binary, "MVP-5.0", TARGET, Path(tempfile.mkdtemp(prefix="local-agent-snapshot-out-")),
                     generated_dir=candidate.docs, home=Path("/home/builder"), extra_roots=())
        self.assertIn("builder's home directory", str(caught.exception))


class BuildEvidenceProducer(unittest.TestCase):
    def record(self, state: tuple[str, bool, bytes], features: str = ri.PROFILE_A_FEATURES) -> tuple[Candidate, str]:
        candidate = Candidate()
        with mock.patch.object(ri, "source_state", return_value=state):
            text = ri.build_evidence(candidate.root, candidate.binary, TARGET, features)
        candidate.evidence.write_text(text, encoding="utf-8")
        return candidate, text

    def test_the_producer_output_is_what_the_consumer_accepts(self) -> None:
        candidate, text = self.record((SHA, False, LOCK))
        document = json.loads(text)
        self.assertEqual(document["binary_sha256"], ri.sha256_bytes(b"binary"))
        self.assertEqual(document["profile"], "dist")
        self.assertEqual(candidate.check(), {"source_sha": SHA, "target": TARGET, "features": "local-agent-minimal"})

    def test_a_dirty_tree_is_recorded_and_then_refused(self) -> None:
        candidate, _ = self.record((SHA, True, LOCK))
        with self.assertRaises(ri.PreflightError):
            candidate.check()

    def test_b_features_are_recorded_honestly_and_then_refused(self) -> None:
        candidate, _ = self.record((SHA, False, LOCK), "local-agent-minimal,local-browser,local-desktop")
        with self.assertRaises(ri.PreflightError):
            candidate.check()

    def test_the_command_writes_one_new_private_file_per_run_and_never_overwrites(self) -> None:
        candidate = Candidate()
        out = Path(tempfile.mkdtemp(prefix="local-agent-preflight-evidence-"))
        argv = ["release_inputs.py", "record-build", "--binary", str(candidate.binary), "--target", TARGET, "--out-dir", str(out),
                "--root", str(candidate.root)]
        paths = []
        for _ in range(2):
            with mock.patch.object(ri.sys, "argv", argv), mock.patch.object(ri, "source_state", return_value=(SHA, False, LOCK)), \
                    mock.patch("builtins.print") as printed:
                self.assertEqual(ri.main(), 0)
            paths.append(Path(json.loads(printed.call_args.args[0])["build_evidence"]))
        self.assertNotEqual(paths[0], paths[1])
        self.assertTrue(all(path.is_file() and oct(path.parent.stat().st_mode & 0o777) == "0o700" for path in paths))

    def test_the_command_fails_when_the_checkout_cannot_be_read(self) -> None:
        candidate = Candidate()
        argv = ["release_inputs.py", "record-build", "--binary", str(candidate.binary), "--target", TARGET,
                "--out-dir", str(candidate.root / "evidence"), "--root", str(candidate.root)]
        with mock.patch.object(ri.sys, "argv", argv), mock.patch.object(ri.sys, "stderr"):
            self.assertEqual(ri.main(), 1)


if __name__ == "__main__":
    unittest.main()
