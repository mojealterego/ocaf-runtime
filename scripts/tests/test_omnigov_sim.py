import unittest
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

from scripts.omnigov_sim import (
    ApprovalToken, ApproverCredential, GovernanceEngine, GovernanceIntent,
    OmniGovError, PqcCapabilities, PolicyRule, validate_pqc_capabilities,
)


KEY1 = b"legal-approval-key-material-longer-than-32"
KEY2 = b"finance-approval-key-material-longer-than"
JOURNAL = b"governance-journal-key-material-longer-32bytes"


def intent(**changes):
    values = {
        "tenant_id": "tenant-a", "actor_id": "agent-1", "action": "media.publish",
        "resource_id": "asset-001", "request_id": "req-001",
        "amount_minor": 500, "risk_level": 2, "manual_override": False,
    }
    values.update(changes)
    return GovernanceIntent(**values)


def engine(pqc=None):
    creds = (
        ApproverCredential("legal-1", "Straznik_Budzetu", KEY1),
        ApproverCredential("finance-1", "Audytor_Gov", KEY2),
    )
    rules = (
        PolicyRule("media.publish", True, 1000, 3,
                   ("Straznik_Budzetu", "Audytor_Gov"), 2, True),
        PolicyRule("agent.stop", True, 0, 4,
                   ("Straznik_Budzetu", "Audytor_Gov"), 2, True),
        PolicyRule("unsafe.action", False, 0, 0, (), 0),
    )
    return GovernanceEngine(creds, rules, JOURNAL, pqc)


def approvals(e, current_intent, now=1000):
    return (
        e.issue_simulated_approval(current_intent, "legal-1", now - 1, now + 300, "nonce-legal"),
        e.issue_simulated_approval(current_intent, "finance-1", now - 1, now + 300, "nonce-finance"),
    )


class PolicyAndApprovalTests(unittest.TestCase):
    def test_allowed_action_requires_two_distinct_approver_roles(self):
        e = engine()
        req = intent()
        result = e.evaluate(req, approvals(e, req), 1000)
        self.assertEqual(result["status"], "ALLOW")
        self.assertEqual(result["approvals_used"], ["legal-1", "finance-1"])
        self.assertFalse(result["production_approved"])
        self.assertEqual(result["external_effect"], "NOT_EXECUTED")

    def test_denies_unknown_disabled_amount_and_risk_excess(self):
        cases = (
            (intent(action="unknown"), "ACTION_NOT_ALLOWLISTED"),
            (intent(action="unsafe.action"), "ACTION_NOT_ALLOWLISTED"),
            (intent(amount_minor=1001), "AMOUNT_LIMIT_EXCEEDED"),
            (intent(risk_level=4), "RISK_LIMIT_EXCEEDED"),
        )
        for req, reason in cases:
            with self.subTest(req=req):
                e = engine()
                result = e.evaluate(req, (), 1000)
                self.assertEqual(result["reason"], reason)

    def test_denies_missing_quorum_wrong_role_and_maker_checker(self):
        req = intent()
        e = engine()
        one = (e.issue_simulated_approval(req, "legal-1", 999, 1200, "one"),)
        self.assertEqual(e.evaluate(req, one, 1000)["reason"], "APPROVAL_QUORUM_MISSING")
        e = engine()
        actor_cred_engine = engine()
        bad = actor_cred_engine.issue_simulated_approval(req, "legal-1", 999, 1200, "bad")
        bad = replace(bad, role="Audytor_Gov")
        other = actor_cred_engine.issue_simulated_approval(req, "finance-1", 999, 1200, "good")
        self.assertEqual(engine().evaluate(req, (bad, other), 1000)["reason"], "UNKNOWN_APPROVER_OR_ROLE_MISMATCH")
        actor_req = intent(actor_id="legal-1")
        e = engine()
        self.assertEqual(e.evaluate(actor_req, approvals(e, actor_req), 1000)["reason"],
                         "MAKER_CHECKER_SEPARATION_VIOLATION")

    def test_denies_expired_scope_tampered_signature_and_replay_nonce(self):
        req = intent()
        e = engine()
        expired = (e.issue_simulated_approval(req, "legal-1", 700, 900, "old"),
                   e.issue_simulated_approval(req, "finance-1", 700, 900, "old2"))
        self.assertEqual(e.evaluate(req, expired, 1000)["reason"], "APPROVAL_SCOPE_OR_EXPIRY_INVALID")
        req2 = intent(request_id="req-2")
        e2 = engine()
        valid = approvals(e2, req2)
        tampered = (replace(valid[0], signature_hmac_sha256="0" * 64), valid[1])
        self.assertEqual(e2.evaluate(req2, tampered, 1000)["reason"], "APPROVAL_SIGNATURE_INVALID")
        self.assertEqual(e2.evaluate(req2, valid, 1000)["status"], "ALLOW")
        req3 = intent(request_id="req-3")
        same_nonce = (
            e2.issue_simulated_approval(req3, "legal-1", 999, 1200, "nonce-legal"),
            e2.issue_simulated_approval(req3, "finance-1", 999, 1200, "new"),
        )
        self.assertEqual(e2.evaluate(req3, same_nonce, 1000)["reason"], "APPROVAL_REPLAY_DETECTED")

    def test_manual_override_requires_dual_control(self):
        req = intent(action="agent.stop", amount_minor=0, manual_override=True)
        e = engine()
        result = e.evaluate(req, approvals(e, req), 1000)
        self.assertEqual(result["status"], "ALLOW")
        req2 = intent(action="agent.stop", amount_minor=0, manual_override=True, request_id="req-2")
        e2 = engine()
        one = (e2.issue_simulated_approval(req2, "legal-1", 999, 1200, "one"),)
        self.assertEqual(e2.evaluate(req2, one, 1000)["reason"], "APPROVAL_QUORUM_MISSING")


class JournalAndCryptoTests(unittest.TestCase):
    def test_journal_is_idempotent_and_tamper_evident(self):
        e = engine()
        req = intent()
        receipt = e.evaluate(req, approvals(e, req), 1000)
        replay = e.evaluate(req, approvals(e, req), 1000)
        self.assertEqual(receipt, replay)
        self.assertTrue(e.verify_journal())
        self.assertEqual(len(e.journal_snapshot()), 1)
        snapshot = [dict(item) for item in e.journal_snapshot()]
        snapshot[0]["reason"] = "ALTERED"
        self.assertFalse(e.verify_journal(tuple(snapshot)))

    def test_changed_request_replay_is_rejected(self):
        e = engine()
        req = intent()
        e.evaluate(req, approvals(e, req), 1000)
        with self.assertRaises(OmniGovError):
            e.evaluate(intent(amount_minor=501), (), 1000)

    def test_pqc_downgrade_is_denied_and_not_claimed_implemented(self):
        unavailable = PqcCapabilities("CLASSIC_ONLY", "CLASSIC_ONLY", False, False, False)
        self.assertFalse(validate_pqc_capabilities(unavailable)[0])
        e = engine(unavailable)
        req = intent()
        result = e.evaluate(req, approvals(e, req), 1000, require_pqc=True)
        self.assertEqual(result["reason"], "PQC_REQUIRED_BUT_UNAVAILABLE")
        self.assertEqual(result["zkp_status"], "NOT_IMPLEMENTED")

    def test_simulated_pqc_adapter_claim_does_not_claim_crypto_verification(self):
        claimed = PqcCapabilities("FIPS203-ML-KEM-768", "FIPS204-ML-DSA-65", True, True, True)
        ok, reason = validate_pqc_capabilities(claimed)
        self.assertTrue(ok)
        self.assertIn("NOT_CRYPTOGRAPHICALLY_VERIFIED", reason)


if __name__ == "__main__":
    unittest.main()
