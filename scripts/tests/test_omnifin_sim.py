import hashlib
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from scripts.omnifin_sim import (
    AdminCredential, FinanceCredential, InvoiceLine, MeterRate,
    OmniFinError, OmniFinLedger,
)


ADMIN_KEY = b"admin-capability-key-material-32-bytes-min"
FINANCE_KEY = b"finance-approval-key-material-32-bytes-min"
PROOF = hashlib.sha256(b"business value source").hexdigest()


def ledger():
    return OmniFinLedger(
        (AdminCredential("admin-1", ("tenant-a",), ("configure_budget", "revoke_wallet"), ADMIN_KEY),),
        (FinanceCredential("finance-1", "FinanceApprover", FINANCE_KEY),),
        (MeterRate("provider-a", "tokens", "rate-v1", 2),
         MeterRate("provider-a", "cpu_ms", "rate-v1", 1)),
    )


def capability(system, tenant="tenant-a", actions=("configure_budget",), nonce="admin-1"):
    return system.issue_admin_capability("admin-1", tenant, actions, 900, 1500, nonce)


def purchase_approval(system, request_id="purchase-1", amount=40, nonce="purchase-approval"):
    return system.issue_purchase_approval("tenant-a", "agent-a", request_id, amount,
                                          "finance-1", 900, 1500, nonce)


class CapabilityAndBudgetTests(unittest.TestCase):
    def setUp(self):
        self.system = ledger()

    def test_budget_configuration_requires_scoped_signed_admin_capability(self):
        with self.assertRaises(OmniFinError):
            self.system.configure_budget(None, "agent-a", 100, 1000)
        cap = capability(self.system)
        self.system.configure_budget(cap, "agent-a", 100, 1000)
        self.assertEqual(self.system.snapshot("tenant-a", "agent-a")["limit_minor"], 100)

    def test_admin_capability_tamper_expiry_cross_tenant_and_replay_are_denied(self):
        cap = capability(self.system)
        tampered = replace(cap, tenant_id="tenant-b")
        with self.assertRaises(OmniFinError):
            self.system.configure_budget(tampered, "agent-a", 100, 1000)
        with self.assertRaises(OmniFinError):
            self.system.configure_budget(cap, "agent-a", 100, 1500)
        with self.assertRaises(OmniFinError):
            self.system.issue_admin_capability("admin-1", "tenant-b", ("configure_budget",),
                                               900, 1200, "other")
        self.system.configure_budget(cap, "agent-a", 100, 1000)
        with self.assertRaises(OmniFinError):
            self.system.configure_budget(cap, "agent-a", 100, 1000)

    def test_budget_cannot_be_reduced_below_reservations_or_committed_cost(self):
        self.system.configure_budget(capability(self.system), "agent-a", 100, 1000)
        self.system.reserve_metering("tenant-a", "agent-a", "event-1",
                                     "provider-a", "tokens", 10, 1000)
        with self.assertRaises(OmniFinError):
            self.system.configure_budget(capability(self.system, nonce="admin-2"),
                                         "agent-a", 19, 1000)

    def test_wallet_revocation_denies_new_spend(self):
        self.system.configure_budget(capability(self.system), "agent-a", 100, 1000)
        cap = capability(self.system, actions=("revoke_wallet",), nonce="revoker")
        self.system.revoke_wallet(cap, "agent-a", "policy incident", 1000)
        with self.assertRaises(OmniFinError):
            self.system.reserve_metering("tenant-a", "agent-a", "e1",
                                         "provider-a", "tokens", 1, 1001)
        self.assertTrue(self.system.snapshot("tenant-a", "agent-a")["wallet_revoked"])


class PurchaseAndMeteringTests(unittest.TestCase):
    def setUp(self):
        self.system = ledger()
        self.system.configure_budget(capability(self.system), "agent-a", 100, 1000)

    def test_purchase_requires_independent_exact_scope_approval_and_budget(self):
        expired = purchase_approval(self.system, "expired-purchase", 10, "expired-approval")
        with self.assertRaises(OmniFinError):
            self.system.reserve_purchase("tenant-a", "agent-a", "expired-purchase",
                                         "agent-buyer", 10, expired, 1500)
        approval = purchase_approval(self.system)
        reservation = self.system.reserve_purchase("tenant-a", "agent-a", "purchase-1",
                                                   "agent-buyer", 40, approval, 1000)
        self.assertEqual(reservation["state"], "RESERVED")
        with self.assertRaises(OmniFinError):
            self.system.reserve_purchase("tenant-a", "agent-a", "purchase-2",
                                         "agent-buyer", 70,
                                         purchase_approval(self.system, "purchase-2", 70, "ap-2"), 1000)

    def test_purchase_denies_maker_checker_tampering_expiry_and_replay(self):
        approval = purchase_approval(self.system)
        with self.assertRaises(OmniFinError):
            self.system.reserve_purchase("tenant-a", "agent-a", "purchase-1",
                                         "finance-1", 40, approval, 1000)
        altered = replace(approval, amount_minor=41)
        with self.assertRaises(OmniFinError):
            self.system.reserve_purchase("tenant-a", "agent-a", "purchase-1",
                                         "agent-buyer", 41, altered, 1000)
        first = self.system.reserve_purchase("tenant-a", "agent-a", "purchase-1",
                                             "agent-buyer", 40, approval, 1000)
        replay = self.system.reserve_purchase("tenant-a", "agent-a", "purchase-1",
                                              "agent-buyer", 40, approval, 1000)
        self.assertEqual(first, replay)
        with self.assertRaises(OmniFinError):
            other = purchase_approval(self.system, "purchase-2", 40, "purchase-approval")
            self.system.reserve_purchase("tenant-a", "agent-a", "purchase-2",
                                         "agent-buyer", 40, other, 1000)

    def test_purchase_settlement_and_release_are_idempotent(self):
        approval = purchase_approval(self.system, "purchase-settle", 40, "purchase-settle-approval")
        reserved = self.system.reserve_purchase("tenant-a", "agent-a", "purchase-settle",
                                                "agent-buyer", 40, approval, 1000)
        receipt_digest = hashlib.sha256(b"simulated purchase receipt").hexdigest()
        committed = self.system.settle_purchase("tenant-a", "agent-a", "purchase-settle",
                                                 "invoice-purchase", receipt_digest, 1001)
        replay = self.system.settle_purchase("tenant-a", "agent-a", "purchase-settle",
                                             "invoice-purchase", receipt_digest, 1002)
        self.assertEqual(committed, replay)
        self.assertEqual(committed["state"], "COMMITTED")
        self.assertEqual(committed["settlement_kind"], "SIMULATED_RECEIPT_NOT_PAYMENT")
        approval2 = purchase_approval(self.system, "purchase-release", 10, "purchase-release-approval")
        self.system.reserve_purchase("tenant-a", "agent-a", "purchase-release",
                                     "agent-buyer", 10, approval2, 1000)
        released = self.system.release_purchase("tenant-a", "agent-a", "purchase-release", "cancelled")
        self.assertEqual(released["state"], "RELEASED")
        self.assertEqual(self.system.snapshot("tenant-a", "agent-a")["reserved_minor"], 0)

    def test_metering_reservation_uses_pinned_integer_rate_and_commit(self):
        reservation = self.system.reserve_metering(
            "tenant-a", "agent-a", "event-1", "provider-a", "tokens", 20, 1000
        )
        self.assertEqual(reservation["amount_minor"], 40)
        self.assertEqual(self.system.snapshot("tenant-a", "agent-a")["reserved_minor"], 40)
        event = self.system.commit_metering(
            "tenant-a", "agent-a", "event-1", "invoice-1", PROOF, 1001
        )
        self.assertEqual(event["amount_minor"], 40)
        snapshot = self.system.snapshot("tenant-a", "agent-a")
        self.assertEqual((snapshot["reserved_minor"], snapshot["committed_minor"]), (0, 40))

    def test_metering_idempotency_unknown_rate_overflow_and_quota(self):
        first = self.system.reserve_metering(
            "tenant-a", "agent-a", "event-1", "provider-a", "tokens", 10, 1000
        )
        replay = self.system.reserve_metering(
            "tenant-a", "agent-a", "event-1", "provider-a", "tokens", 10, 1000
        )
        self.assertEqual(first, replay)
        with self.assertRaises(OmniFinError):
            self.system.reserve_metering("tenant-a", "agent-a", "event-1",
                                         "provider-a", "tokens", 11, 1000)
        with self.assertRaises(OmniFinError):
            self.system.reserve_metering("tenant-a", "agent-a", "x",
                                         "unknown", "tokens", 1, 1000)
        with self.assertRaises(OmniFinError):
            self.system.reserve_metering("tenant-a", "agent-a", "big",
                                         "provider-a", "tokens", 100, 1000)

    def test_concurrent_metering_cannot_exceed_agent_budget(self):
        def reserve(index):
            try:
                return self.system.reserve_metering(
                    "tenant-a", "agent-a", f"e-{index}", "provider-a", "tokens", 30, 1000
                )["state"]
            except OmniFinError:
                return "DENIED"
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(reserve, range(8)))
        self.assertEqual(outcomes.count("RESERVED"), 1)
        self.assertEqual(outcomes.count("DENIED"), 7)


class InvoiceAndRoiTests(unittest.TestCase):
    def setUp(self):
        self.system = ledger()
        self.system.configure_budget(capability(self.system), "agent-a", 500, 1000)
        for event_id, metric, quantity in (("e1", "tokens", 100), ("e2", "cpu_ms", 50)):
            self.system.reserve_metering("tenant-a", "agent-a", event_id,
                                         "provider-a", metric, quantity, 1000)
            self.system.commit_metering("tenant-a", "agent-a", event_id,
                                        "invoice-1", PROOF, 1001)

    def test_invoice_reconciles_exact_event_set_and_amounts(self):
        receipt = self.system.reconcile_invoice("tenant-a", "provider-a", "invoice-1", (
            InvoiceLine("line-1", "e1", "provider-a", 200),
            InvoiceLine("line-2", "e2", "provider-a", 50),
        ))
        self.assertEqual(receipt["total_minor"], 250)
        self.assertEqual(receipt["status"], "RECONCILED_SIMULATION")

    def test_invoice_denies_missing_duplicate_wrong_provider_and_wrong_amount(self):
        with self.assertRaises(OmniFinError):
            self.system.reconcile_invoice("tenant-a", "provider-a", "invoice-1",
                                          (InvoiceLine("l1", "e1", "provider-a", 200),))
        with self.assertRaises(OmniFinError):
            self.system.reconcile_invoice("tenant-a", "provider-a", "invoice-1", (
                InvoiceLine("l1", "e1", "provider-a", 200),
                InvoiceLine("l1", "e2", "provider-a", 50),
            ))
        with self.assertRaises(OmniFinError):
            self.system.reconcile_invoice("tenant-a", "provider-a", "invoice-1", (
                InvoiceLine("l1", "e1", "provider-a", 201),
                InvoiceLine("l2", "e2", "provider-a", 50),
            ))
        with self.assertRaises(OmniFinError):
            self.system.reconcile_invoice("tenant-a", "provider-a", "invoice-1", (
                InvoiceLine("l1", "e1", "provider-b", 200),
                InvoiceLine("l2", "e2", "provider-a", 50),
            ))
        with self.assertRaises(OmniFinError):
            self.system.reconcile_invoice("tenant-b", "provider-a", "invoice-1", (
                InvoiceLine("l1", "e1", "provider-a", 200),
                InvoiceLine("l2", "e2", "provider-a", 50),
            ))

    def test_approved_value_produces_auditable_integer_roi(self):
        approval = self.system.issue_business_value_approval(
            "tenant-a", "agent-a", "task-1", 500, PROOF, "finance-1", 1500, "value-nonce"
        )
        self.system.record_business_value(approval, 1000)
        report = self.system.roi_report("tenant-a", "agent-a")
        self.assertEqual(report["committed_cost_minor"], 250)
        self.assertEqual(report["approved_business_value_minor"], 500)
        self.assertEqual(report["roi_percent"], "100.00")
        self.assertEqual(report["net_value_minor"], 250)

    def test_business_value_requires_signature_and_prevents_replay(self):
        approval = self.system.issue_business_value_approval(
            "tenant-a", "agent-a", "task-1", 500, PROOF, "finance-1", 1500, "value-nonce"
        )
        with self.assertRaises(OmniFinError):
            self.system.record_business_value(replace(approval, value_minor=501), 1000)
        first = self.system.record_business_value(approval, 1000)
        replay = self.system.record_business_value(approval, 1000)
        self.assertEqual(first, replay)


if __name__ == "__main__":
    unittest.main()
