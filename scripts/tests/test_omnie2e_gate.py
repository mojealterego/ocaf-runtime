import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.omnie2e_gate import GateError, propose_locator_repair, validate_manifest, verify_evidence


COMMIT = "a" * 40


def manifest_for(artifact_bytes: bytes) -> dict:
    digest = hashlib.sha256(artifact_bytes).hexdigest()
    platform = {
        "build_kind": "native",
        "build_status": "PASS",
        "artifact": "artifacts/app.bin",
        "artifact_sha256": digest,
        "test_status": "PASS",
        "test_count": 3,
        "runtime": "pinned-test-runtime",
    }
    return {
        "schema_version": 1,
        "stage_id": "0.58",
        "source_commit": COMMIT,
        "run_id": "run-20261209-001",
        "platforms": {name: dict(platform) for name in ("android", "ios", "desktop")},
        "qa": {
            "e2e_status": "PASS",
            "scenario_count": 12,
            "assertions_preserved": True,
            "self_healing_approval_required": True,
            "trace_id": "trace-001",
        },
    }


class ManifestContractTests(unittest.TestCase):
    def test_valid_manifest_accepts_exact_platform_matrix(self):
        self.assertEqual(validate_manifest(json.dumps(manifest_for(b"artifact")).encode())["stage_id"], "0.58")

    def test_rejects_empty_and_oversized_manifest(self):
        with self.assertRaises(GateError):
            validate_manifest(b"")
        with self.assertRaises(GateError):
            validate_manifest(b" " * (2 * 1024 * 1024 + 1))

    def test_rejects_invalid_utf8_and_json(self):
        for raw in (b"\xff", b"{"):
            with self.subTest(raw=raw), self.assertRaises(GateError):
                validate_manifest(raw)

    def test_rejects_unknown_top_level_key(self):
        data = manifest_for(b"x")
        data["extra"] = True
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())

    def test_rejects_duplicate_json_keys_at_nested_levels(self):
        raw = json.dumps(manifest_for(b"x"))
        raw = raw.replace('"run_id": "run-20261209-001"', '"run_id": "first", "run_id": "second"')
        with self.assertRaises(GateError):
            validate_manifest(raw.encode("utf-8"))

    def test_rejects_boolean_schema_version(self):
        data = manifest_for(b"x")
        data["schema_version"] = True
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())

    def test_rejects_missing_platform(self):
        data = manifest_for(b"x")
        del data["platforms"]["ios"]
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())

    def test_rejects_simulation_as_native_build(self):
        data = manifest_for(b"x")
        data["platforms"]["ios"]["build_kind"] = "simulation"
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())

    def test_rejects_failed_platform_test_and_zero_count(self):
        for field, value in (("test_status", "FAIL"), ("test_count", 0), ("test_count", True)):
            data = manifest_for(b"x")
            data["platforms"]["android"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(GateError):
                validate_manifest(json.dumps(data).encode())

    def test_rejects_assertion_mutation_or_unapproved_healing_policy(self):
        data = manifest_for(b"x")
        data["qa"]["assertions_preserved"] = False
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())
        data = manifest_for(b"x")
        data["qa"]["self_healing_approval_required"] = False
        with self.assertRaises(GateError):
            validate_manifest(json.dumps(data).encode())


class EvidenceVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "artifacts").mkdir()
        (self.root / "artifacts" / "app.bin").write_bytes(b"native-app-artifact")
        data = manifest_for(b"native-app-artifact")
        (self.root / "omnie2e-manifest.json").write_text(json.dumps(data), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_verifies_three_platform_artifacts_and_commit(self):
        report = verify_evidence(Path("omnie2e-manifest.json"), self.root, COMMIT)
        self.assertEqual(report["acceptance_status"], "NATIVE_E2E_EVIDENCE_VERIFIED")
        self.assertEqual(set(report["platforms"]), {"android", "ios", "desktop"})
        self.assertFalse(report["production_approved"])
        self.assertEqual(report["release_admission"], "DENY_EXTERNAL_RELEASE")

    def test_rejects_wrong_commit(self):
        with self.assertRaises(GateError):
            verify_evidence(Path("omnie2e-manifest.json"), self.root, "b" * 40)

    def test_rejects_tampered_artifact(self):
        (self.root / "artifacts" / "app.bin").write_bytes(b"tampered")
        with self.assertRaises(GateError):
            verify_evidence(Path("omnie2e-manifest.json"), self.root, COMMIT)

    def test_rejects_path_traversal_and_non_normalized_paths(self):
        for unsafe_path in ("../outside.bin", "./artifacts/app.bin", "artifacts" + chr(92) + ".." + chr(92) + "outside.bin"):
            data = json.loads((self.root / "omnie2e-manifest.json").read_text())
            data["platforms"]["android"]["artifact"] = unsafe_path
            (self.root / "omnie2e-manifest.json").write_text(json.dumps(data))
            with self.subTest(path=unsafe_path), self.assertRaises(GateError):
                verify_evidence(Path("omnie2e-manifest.json"), self.root, COMMIT)

    def test_rejects_symlink_artifact(self):
        target = self.root / "artifacts" / "real.bin"
        target.write_bytes(b"native-app-artifact")
        (self.root / "artifacts" / "app.bin").unlink()
        (self.root / "artifacts" / "app.bin").symlink_to(target)
        with self.assertRaises(GateError):
            verify_evidence(Path("omnie2e-manifest.json"), self.root, COMMIT)


class SelfHealingTests(unittest.TestCase):
    def test_locator_repair_waits_for_exact_assertion_digest_approval(self):
        proposal = propose_locator_repair("text=Continue", "#continue-old", "#continue-new")
        self.assertEqual(proposal["status"], "AWAITING_APPROVAL")
        self.assertFalse(proposal["assertion_changed"])
        approved = propose_locator_repair(
            "text=Continue", "#continue-old", "#continue-new", proposal["assertion_sha256"]
        )
        self.assertEqual(approved["status"], "APPROVED")
        self.assertEqual(approved["original_assertion"], "text=Continue")

    def test_rejects_empty_or_identical_locator(self):
        for args in (("", "#old", "#new"), ("assert", "#same", "#same")):
            with self.subTest(args=args), self.assertRaises(GateError):
                propose_locator_repair(*args)


if __name__ == "__main__":
    unittest.main()
