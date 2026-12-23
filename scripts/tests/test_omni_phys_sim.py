import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from scripts.omni_phys_sim import (
    Decision, DenyReason, DeviceIdentity, OmniPhysSimulator, PhysicalCommand,
    SafetySnapshot,
)


class OmniPhysSimulationTests(unittest.TestCase):
    def setUp(self):
        self.sim = OmniPhysSimulator(
            b"omni-phys-capability-key-material-32!!",
            b"omni-phys-identity-key-material-32!!!",
        )
        self.identity = self.sim.issue_device_identity(
            "robot_01", "tenant_a", "a" * 64
        )
        self.safety = SafetySnapshot(
            False, 100, 5, (("guard_closed", True), ("zone_clear", True)), True
        )
        self.cap = self.sim.issue_capability(
            "tenant_a", "operator_01", "robot_01",
            frozenset({"arm.move", "arm.stop"}), 100, 120, "nonce_0001"
        )
        self.command = PhysicalCommand(
            "cmd_0001", "tenant_a", "operator_01", "robot_01", "arm.move", 100, self.cap
        )

    def evaluate(self, command=None, identity=None, safety=None, now=101):
        return self.sim.evaluate(
            command or self.command, identity or self.identity,
            safety or self.safety, now=now
        )

    def test_valid_request_is_simulation_only(self):
        result = self.evaluate()
        self.assertEqual(result.decision, Decision.ALLOW_SIMULATION)
        self.assertEqual(result.reason, "SIMULATION_ONLY")
        self.assertEqual(result.simulated_safe_state, "SAFE_SIMULATED_HOLD")
        self.assertEqual(len(result.command_digest), 64)

    def test_unauthenticated_device_denied(self):
        result = self.evaluate(identity=replace(self.identity, authenticated=False))
        self.assertEqual(result.reason, DenyReason.DEVICE_UNAUTHENTICATED.value)

    def test_cross_tenant_and_wrong_device_denied(self):
        self.assertEqual(
            self.evaluate(identity=replace(self.identity, tenant_id="tenant_b")).reason,
            DenyReason.TENANT_MISMATCH.value
        )
        self.assertEqual(
            self.evaluate(identity=replace(self.identity, device_id="robot_02")).reason,
            DenyReason.TENANT_MISMATCH.value
        )

    def test_unsigned_and_tampered_device_identity_proofs_are_denied(self):
        unsigned = replace(self.identity, identity_signature="")
        self.assertEqual(
            self.evaluate(identity=unsigned).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

        tampered = replace(self.identity, identity_signature="0" * 64)
        self.assertEqual(
            self.evaluate(identity=tampered).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

        unauthenticated = replace(self.identity, authenticated=False)
        self.assertEqual(
            self.evaluate(identity=unauthenticated).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

    def test_signed_device_identity_proof_cannot_be_transplanted(self):
        transplanted_identity = replace(self.identity, device_id="robot_02")
        capability = self.sim.issue_capability(
            "tenant_a", "operator_01", "robot_02",
            frozenset({"arm.move"}), 100, 120, "nonce_robot_02"
        )
        transplanted_command = replace(
            self.command, device_id="robot_02", capability=capability
        )
        self.assertEqual(
            self.evaluate(command=transplanted_command, identity=transplanted_identity).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

    def test_identity_proof_from_untrusted_authority_key_is_denied(self):
        foreign_issuer = OmniPhysSimulator(
            b"omni-phys-foreign-capability-key-32!!",
            b"omni-phys-foreign-identity-key-32!!!",
        )
        foreign_identity = foreign_issuer.issue_device_identity(
            "robot_01", "tenant_a", "a" * 64
        )
        self.assertEqual(
            self.evaluate(identity=foreign_identity).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

    def test_identity_proof_cannot_be_reused_as_capability_signature(self):
        forged_capability = replace(self.cap, signature=self.identity.identity_signature)
        forged_command = replace(self.command, capability=forged_capability)
        self.assertEqual(
            self.evaluate(command=forged_command).reason,
            DenyReason.INVALID_CAPABILITY.value
        )

    def test_simulator_rejects_reused_capability_and_identity_keys(self):
        shared_key = b"omni-phys-shared-test-key-material-32!!"
        with self.assertRaises(ValueError):
            OmniPhysSimulator(shared_key, shared_key)

    def test_device_identity_credential_digest_is_validated(self):
        with self.assertRaises(ValueError):
            self.sim.issue_device_identity("robot_01", "tenant_a", "not-a-sha256")
        changed_digest = replace(self.identity, credential_digest="b" * 64)
        self.assertEqual(
            self.evaluate(identity=changed_digest).reason,
            DenyReason.DEVICE_UNAUTHENTICATED.value
        )

    def test_missing_physical_permission_denied(self):
        cmd = replace(self.command, action="arm.calibrate")
        self.assertEqual(self.evaluate(command=cmd).reason,
                         DenyReason.PHYSICAL_PERMISSION_MISSING.value)

    def test_expired_capability_denied(self):
        self.assertEqual(self.evaluate(now=120).reason,
                         DenyReason.EXPIRED_CAPABILITY.value)

    def test_capability_tampering_denied(self):
        cap = replace(self.cap, actions=frozenset({"arm.move", "arm.calibrate"}))
        self.assertEqual(self.evaluate(command=replace(self.command, capability=cap)).reason,
                         DenyReason.INVALID_CAPABILITY.value)

    def test_nonce_replay_denied(self):
        self.assertEqual(self.evaluate().decision, Decision.ALLOW_SIMULATION)
        replay = replace(self.command, command_id="cmd_0002")
        self.assertEqual(self.evaluate(command=replay).reason, DenyReason.REPLAY.value)

    def test_estop_latched_denies(self):
        safety = replace(self.safety, estop_latched=True)
        self.assertEqual(self.evaluate(safety=safety).reason, DenyReason.ESTOP_LATCHED.value)

    def test_watchdog_timeout_denies(self):
        safety = replace(self.safety, watchdog_last_heartbeat=90)
        self.assertEqual(self.evaluate(safety=safety).reason, DenyReason.WATCHDOG_EXPIRED.value)

    def test_open_or_missing_interlock_denies(self):
        for interlocks in ((("guard_closed", False),), ()):
            with self.subTest(interlocks=interlocks):
                self.assertEqual(
                    self.evaluate(safety=replace(self.safety, interlocks=interlocks)).reason,
                    DenyReason.INTERLOCK_OPEN.value
                )

    def test_offline_and_device_fault_deny(self):
        self.assertEqual(
            self.evaluate(safety=replace(self.safety, online=False)).reason,
            DenyReason.OFFLINE.value
        )
        self.assertEqual(
            self.evaluate(safety=replace(self.safety, device_fault=True)).reason,
            DenyReason.DEVICE_FAULT.value
        )

    def test_duplicate_command_id_denied(self):
        self.assertEqual(self.evaluate().decision, Decision.ALLOW_SIMULATION)
        new_cap = self.sim.issue_capability(
            "tenant_a", "operator_01", "robot_01", frozenset({"arm.move"}),
            101, 121, "nonce_0002"
        )
        duplicate = replace(self.command, capability=new_cap)
        self.assertEqual(self.evaluate(command=duplicate, now=102).reason,
                         DenyReason.REPLAY.value)

    def test_concurrent_replay_is_serialized(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.evaluate(), range(8)))
        allowed = [r for r in results if r.decision == Decision.ALLOW_SIMULATION]
        self.assertEqual(len(allowed), 1)
        self.assertEqual(sum(r.reason == DenyReason.REPLAY.value for r in results), 7)

    def test_stale_command_timestamp_denied(self):
        stale = replace(self.command, issued_at=60)
        self.assertEqual(self.evaluate(command=stale).reason,
                         DenyReason.EXPIRED_CAPABILITY.value)

    def test_malformed_safety_and_capability_inputs_fail_closed(self):
        malformed_safety = replace(self.safety, online="false")
        self.assertEqual(self.evaluate(safety=malformed_safety).reason,
                         DenyReason.INVALID_INPUT.value)
        malformed_capability = replace(self.cap, actions=None)
        malformed_command = replace(self.command, capability=malformed_capability)
        self.assertEqual(self.evaluate(command=malformed_command).reason,
                         DenyReason.INVALID_CAPABILITY.value)

    def test_invalid_clock_and_unbounded_capability_denied(self):
        self.assertEqual(self.evaluate(now=0).reason, DenyReason.INVALID_INPUT.value)
        with self.assertRaises(ValueError):
            self.sim.issue_capability(
                "tenant_a", "operator_01", "robot_01", frozenset({"arm.move"}),
                100, 131, "nonce_long"
            )


if __name__ == "__main__":
    unittest.main()
