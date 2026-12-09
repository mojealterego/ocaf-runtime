import hashlib
import unittest
from concurrent.futures import ThreadPoolExecutor

from scripts.omnie2e_sim import (
    BuildRequest, OmniE2EError, OmniE2ESimulator, ScenarioStep,
    UiScenarioSimulator, propose_locator_repair,
)


COMMIT = "a" * 40
SOURCE = hashlib.sha256(b"source-tree").hexdigest()


def request(**changes):
    values = {
        "tenant_id": "tenant-a", "run_id": "run-001",
        "source_commit": COMMIT, "source_digest": SOURCE,
        "app_id": "com.example.ocaf",
        "targets": ("android", "ios", "desktop"),
    }
    values.update(changes)
    return BuildRequest(**values)


class BuildSimulationTests(unittest.TestCase):
    def setUp(self):
        self.sim = OmniE2ESimulator()

    def test_build_produces_three_platform_bound_simulation_receipts(self):
        result = self.sim.build(request())
        self.assertEqual(set(result["platforms"]), {"android", "ios", "desktop"})
        self.assertEqual(result["status"], "PASS")
        self.assertFalse(result["native_build_verified"])
        self.assertFalse(result["production_approved"])
        self.assertEqual(result["external_release"], "DENY")
        for artifact in result["platforms"].values():
            self.assertEqual(artifact["artifact_kind"], "SIMULATION_BUNDLE")
            self.assertEqual(len(artifact["sha256"]), 64)

    def test_identical_replay_is_idempotent(self):
        first = self.sim.build(request())
        second = self.sim.build(request())
        self.assertEqual(first, second)

    def test_idempotency_key_cannot_be_reused_for_different_source(self):
        self.sim.build(request())
        with self.assertRaises(OmniE2EError):
            self.sim.build(request(source_digest="b" * 64))

    def test_invalid_commit_digest_identity_and_missing_targets_are_rejected(self):
        cases = [
            request(source_commit="main"),
            request(source_digest="not-a-digest"),
            request(tenant_id="../tenant"),
            request(targets=("android", "ios")),
            request(targets=("android", "ios", "ios")),
        ]
        for item in cases:
            with self.subTest(item=item), self.assertRaises(OmniE2EError):
                self.sim.build(item)

    def test_concurrent_duplicate_requests_return_same_receipt(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            receipts = list(pool.map(lambda _: self.sim.build(request()), range(24)))
        self.assertTrue(all(item == receipts[0] for item in receipts))


class UiScenarioTests(unittest.TestCase):
    def setUp(self):
        self.runner = UiScenarioSimulator()

    def test_launch_tap_assert_and_restart_scenario(self):
        result = self.runner.run("android-smoke", (
            ScenarioStep("launch"),
            ScenarioStep("tap", "Projects"),
            ScenarioStep("assert_text", "Projects"),
            ScenarioStep("restart"),
            ScenarioStep("assert_text", "Home"),
        ))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["tap_count"], 1)
        self.assertTrue(result["assertions_preserved"])

    def test_failed_assertion_stops_scenario(self):
        with self.assertRaises(OmniE2EError):
            self.runner.run("failed-assert", (
                ScenarioStep("launch"), ScenarioStep("assert_text", "Secret"),
            ))

    def test_rejects_unknown_action_and_unbounded_scenario(self):
        with self.assertRaises(OmniE2EError):
            self.runner.run("unknown", (ScenarioStep("shell", "whoami"),))
        with self.assertRaises(OmniE2EError):
            self.runner.run("empty", ())


class SelfHealingTests(unittest.TestCase):
    def test_locator_change_requires_exact_assertion_approval(self):
        proposal = propose_locator_repair("text=Save", "#save-old", "#save-new")
        self.assertEqual(proposal["status"], "AWAITING_APPROVAL")
        approved = propose_locator_repair(
            "text=Save", "#save-old", "#save-new", proposal["assertion_sha256"]
        )
        self.assertEqual(approved["status"], "APPROVED")
        self.assertFalse(approved["assertion_changed"])
        self.assertEqual(approved["original_assertion"], "text=Save")

    def test_rejects_empty_or_identical_locator(self):
        with self.assertRaises(OmniE2EError):
            propose_locator_repair("", "#old", "#new")
        with self.assertRaises(OmniE2EError):
            propose_locator_repair("assert", "#same", "#same")


if __name__ == "__main__":
    unittest.main()
