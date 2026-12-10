"""OmniFin 0.65: per-agent FinOps, metering and invoice simulation.

The Rust SQLite FinOpsLedger remains the durable reservation primitive.
This Python layer models capability-gated administration, metering receipts,
invoice reconciliation and ROI evidence with deterministic in-memory adapters.
It never charges money, settles Lightning or contacts provider billing APIs.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import hmac
import json
import re
import threading
from typing import Any


class OmniFinError(ValueError):
    """FinOps identity, quota, metering, invoice or ROI policy denied."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_MAX_MINOR = 2**63 - 1


@dataclass(frozen=True)
class AdminCredential:
    principal_id: str
    tenant_ids: tuple[str, ...]
    actions: tuple[str, ...]
    key: bytes


@dataclass(frozen=True)
class AdminCapability:
    principal_id: str
    tenant_id: str
    actions: tuple[str, ...]
    issued_at_unix: int
    expires_at_unix: int
    nonce: str
    signature_hmac_sha256: str


@dataclass(frozen=True)
class FinanceCredential:
    principal_id: str
    role: str
    key: bytes


@dataclass(frozen=True)
class PurchaseApproval:
    approver_id: str
    role: str
    tenant_id: str
    agent_id: str
    request_id: str
    amount_minor: int
    issued_at_unix: int
    expires_at_unix: int
    nonce: str
    signature_hmac_sha256: str


@dataclass(frozen=True)
class MeterRate:
    provider_id: str
    metric: str
    rate_version: str
    price_minor_per_unit: int


@dataclass(frozen=True)
class InvoiceLine:
    line_id: str
    event_id: str
    provider_id: str
    amount_minor: int


@dataclass(frozen=True)
class BusinessValueApproval:
    approver_id: str
    tenant_id: str
    agent_id: str
    task_id: str
    value_minor: int
    proof_sha256: str
    expires_at_unix: int
    nonce: str
    signature_hmac_sha256: str


def _id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise OmniFinError(f"invalid {field}")
    return value


def _amount(value: int, field: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= _MAX_MINOR:
        raise OmniFinError(f"{field} must be integer minor units within bounds")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class OmniFinLedger:
    """Atomic per-process budget ledger with signed capabilities and billing evidence."""

    def __init__(self, admin_credentials: tuple[AdminCredential, ...],
                 finance_credentials: tuple[FinanceCredential, ...],
                 rates: tuple[MeterRate, ...]) -> None:
        self._admins: dict[str, AdminCredential] = {}
        for credential in admin_credentials:
            if not isinstance(credential, AdminCredential):
                raise OmniFinError("invalid admin credential")
            _id(credential.principal_id, "admin principal")
            if not isinstance(credential.key, bytes) or len(credential.key) < 32:
                raise OmniFinError("admin key must contain at least 32 bytes")
            if (not isinstance(credential.tenant_ids, tuple) or not credential.tenant_ids
                    or not isinstance(credential.actions, tuple)):
                raise OmniFinError("admin credential scope invalid")
            for tenant in credential.tenant_ids:
                _id(tenant, "admin tenant")
            for action in credential.actions:
                _id(action, "admin action")
            if credential.principal_id in self._admins:
                raise OmniFinError("duplicate admin principal")
            self._admins[credential.principal_id] = credential
        self._finance: dict[str, FinanceCredential] = {}
        for credential in finance_credentials:
            if not isinstance(credential, FinanceCredential):
                raise OmniFinError("invalid finance credential")
            _id(credential.principal_id, "finance principal")
            _id(credential.role, "finance role")
            if not isinstance(credential.key, bytes) or len(credential.key) < 32:
                raise OmniFinError("finance key must contain at least 32 bytes")
            self._finance[credential.principal_id] = credential
        self._rates: dict[tuple[str, str], MeterRate] = {}
        for rate in rates:
            if not isinstance(rate, MeterRate):
                raise OmniFinError("invalid provider metering rate")
            _id(rate.provider_id, "provider_id")
            _id(rate.metric, "metric")
            _id(rate.rate_version, "rate_version")
            _amount(rate.price_minor_per_unit, "rate", allow_zero=True)
            key = (rate.provider_id, rate.metric)
            if key in self._rates:
                raise OmniFinError("duplicate provider metric rate")
            self._rates[key] = rate
        self._budgets: dict[tuple[str, str], dict[str, Any]] = {}
        self._reservations: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._meter_events: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._invoice_receipts: dict[tuple[str, str], dict[str, Any]] = {}
        self._business_values: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._used_admin_nonces: set[tuple[str, str]] = set()
        self._used_finance_nonces: set[tuple[str, str]] = set()
        self._lock = threading.RLock()

    def issue_admin_capability(self, principal_id: str, tenant_id: str, actions: tuple[str, ...],
                               issued_at_unix: int, expires_at_unix: int, nonce: str) -> AdminCapability:
        """Test-only signing adapter. Production identity must be issued by OCAF IAM/OMAt."""
        _id(principal_id, "admin principal")
        _id(tenant_id, "admin tenant")
        credential = self._admins.get(principal_id)
        if credential is None or tenant_id not in credential.tenant_ids:
            raise OmniFinError("admin principal or tenant is not authorized")
        if (not isinstance(actions, tuple) or not actions
                or not all(isinstance(action, str) for action in actions)):
            raise OmniFinError("requested admin actions must be a non-empty tuple of strings")
        for action in actions:
            _id(action, "admin action")
        if not set(actions).issubset(credential.actions):
            raise OmniFinError("requested capability exceeds admin policy")
        _id(nonce, "admin nonce")
        if (isinstance(issued_at_unix, bool) or not isinstance(issued_at_unix, int)
                or isinstance(expires_at_unix, bool) or not isinstance(expires_at_unix, int)
                or issued_at_unix <= 0 or expires_at_unix <= issued_at_unix
                or expires_at_unix - issued_at_unix > 900):
            raise OmniFinError("admin capability lifetime outside 1..900 seconds")
        payload = {
            "principal_id": principal_id, "tenant_id": tenant_id, "actions": list(actions),
            "issued_at_unix": issued_at_unix, "expires_at_unix": expires_at_unix, "nonce": nonce,
        }
        signature = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        return AdminCapability(principal_id, tenant_id, actions, issued_at_unix,
                               expires_at_unix, nonce, signature)

    def _verify_admin(self, capability: AdminCapability, tenant_id: str,
                      action: str, now_unix: int) -> None:
        if not isinstance(capability, AdminCapability):
            raise OmniFinError("signed admin capability required")
        _id(capability.principal_id, "admin principal")
        _id(capability.tenant_id, "admin tenant")
        _id(capability.nonce, "admin nonce")
        if (not isinstance(capability.actions, tuple)
                or not all(isinstance(item, str) for item in capability.actions)):
            raise OmniFinError("admin capability actions invalid")
        if (isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0
                or isinstance(capability.issued_at_unix, bool) or not isinstance(capability.issued_at_unix, int)
                or isinstance(capability.expires_at_unix, bool) or not isinstance(capability.expires_at_unix, int)):
            raise OmniFinError("admin capability timestamps invalid")
        credential = self._admins.get(capability.principal_id)
        if credential is None or capability.tenant_id != tenant_id or tenant_id not in credential.tenant_ids:
            raise OmniFinError("admin tenant identity mismatch")
        _id(action, "admin action")
        if action not in capability.actions or action not in credential.actions:
            raise OmniFinError("admin capability does not grant requested action")
        if (capability.issued_at_unix > now_unix or capability.expires_at_unix <= now_unix
                or capability.expires_at_unix <= capability.issued_at_unix
                or capability.expires_at_unix - capability.issued_at_unix > 900):
            raise OmniFinError("admin capability expired or not yet valid")
        payload = {
            "principal_id": capability.principal_id, "tenant_id": capability.tenant_id,
            "actions": list(capability.actions), "issued_at_unix": capability.issued_at_unix,
            "expires_at_unix": capability.expires_at_unix, "nonce": capability.nonce,
        }
        expected = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        if (not isinstance(capability.signature_hmac_sha256, str)
                or not hmac.compare_digest(expected, capability.signature_hmac_sha256)):
            raise OmniFinError("admin capability signature invalid")
        if (capability.principal_id, capability.nonce) in self._used_admin_nonces:
            raise OmniFinError("admin capability replay detected")

    def configure_budget(self, capability: AdminCapability, agent_id: str,
                         limit_minor: int, now_unix: int) -> dict[str, Any]:
        if not isinstance(capability, AdminCapability):
            raise OmniFinError("signed admin capability required")
        _id(agent_id, "agent_id")
        limit = _amount(limit_minor, "limit", allow_zero=True)
        _id(capability.tenant_id, "tenant_id")
        with self._lock:
            self._verify_admin(capability, capability.tenant_id, "configure_budget", now_unix)
            key = (capability.tenant_id, agent_id)
            current = self._budgets.get(key, {"limit_minor": 0, "reserved_minor": 0,
                                               "committed_minor": 0, "wallet_revoked": False})
            used = current["reserved_minor"] + current["committed_minor"]
            if limit < used:
                raise OmniFinError("budget cannot be reduced below reserved plus committed spend")
            current["limit_minor"] = limit
            self._budgets[key] = current
            self._used_admin_nonces.add((capability.principal_id, capability.nonce))
            return self.snapshot(*key)

    def revoke_wallet(self, capability: AdminCapability, agent_id: str,
                      reason: str, now_unix: int) -> dict[str, Any]:
        if not isinstance(capability, AdminCapability):
            raise OmniFinError("signed admin capability required")
        _id(agent_id, "agent_id")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 512:
            raise OmniFinError("wallet revocation reason required")
        with self._lock:
            self._verify_admin(capability, capability.tenant_id, "revoke_wallet", now_unix)
            key = (capability.tenant_id, agent_id)
            budget = self._budgets.get(key)
            if budget is None:
                raise OmniFinError("budget must be configured before wallet revocation")
            budget["wallet_revoked"] = True
            self._used_admin_nonces.add((capability.principal_id, capability.nonce))
            return self.snapshot(*key)

    def issue_purchase_approval(self, tenant_id: str, agent_id: str, request_id: str,
                                amount_minor: int, approver_id: str,
                                issued_at_unix: int, expires_at_unix: int,
                                nonce: str) -> PurchaseApproval:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(request_id, "request_id")
        amount = _amount(amount_minor, "purchase amount")
        _id(nonce, "purchase approval nonce")
        _id(approver_id, "FinanceApprover principal")
        credential = self._finance.get(approver_id)
        if credential is None or credential.role != "FinanceApprover":
            raise OmniFinError("independent FinanceApprover required")
        if (isinstance(issued_at_unix, bool) or not isinstance(issued_at_unix, int)
                or isinstance(expires_at_unix, bool) or not isinstance(expires_at_unix, int)
                or issued_at_unix <= 0 or expires_at_unix <= issued_at_unix
                or expires_at_unix - issued_at_unix > 900):
            raise OmniFinError("purchase approval lifetime outside 1..900 seconds")
        payload = {
            "approver_id": approver_id, "role": credential.role, "tenant_id": tenant_id,
            "agent_id": agent_id, "request_id": request_id, "amount_minor": amount,
            "issued_at_unix": issued_at_unix, "expires_at_unix": expires_at_unix, "nonce": nonce,
        }
        signature = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        return PurchaseApproval(**payload, signature_hmac_sha256=signature)

    def _verify_purchase_approval(self, approval: PurchaseApproval, tenant_id: str,
                                  agent_id: str, request_id: str, amount: int,
                                  actor_id: str, now_unix: int) -> tuple[str, str]:
        if not isinstance(approval, PurchaseApproval):
            raise OmniFinError("explicit purchase approval required")
        _id(approval.approver_id, "purchase approver")
        _id(approval.role, "purchase approval role")
        _id(approval.nonce, "purchase approval nonce")
        credential = self._finance.get(approval.approver_id)
        if credential is None or credential.role != "FinanceApprover" or approval.role != credential.role:
            raise OmniFinError("purchase approver identity or role invalid")
        if approval.approver_id == actor_id:
            raise OmniFinError("maker-checker separation required")
        if (approval.tenant_id != tenant_id or approval.agent_id != agent_id
                or approval.request_id != request_id or approval.amount_minor != amount):
            raise OmniFinError("purchase approval scope mismatch")
        if (isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0
                or isinstance(approval.issued_at_unix, bool) or not isinstance(approval.issued_at_unix, int)
                or isinstance(approval.expires_at_unix, bool) or not isinstance(approval.expires_at_unix, int)
                or approval.issued_at_unix <= 0 or approval.issued_at_unix > now_unix
                or approval.expires_at_unix <= now_unix
                or approval.expires_at_unix <= approval.issued_at_unix
                or approval.expires_at_unix - approval.issued_at_unix > 900):
            raise OmniFinError("purchase approval expired")
        payload = {
            "approver_id": approval.approver_id, "role": approval.role,
            "tenant_id": approval.tenant_id, "agent_id": approval.agent_id,
            "request_id": approval.request_id, "amount_minor": approval.amount_minor,
            "issued_at_unix": approval.issued_at_unix, "expires_at_unix": approval.expires_at_unix,
            "nonce": approval.nonce,
        }
        expected = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        if (not isinstance(approval.signature_hmac_sha256, str)
                or not hmac.compare_digest(expected, approval.signature_hmac_sha256)):
            raise OmniFinError("purchase approval signature invalid")
        nonce_key = (approval.approver_id, approval.nonce)
        return nonce_key

    def reserve_purchase(self, tenant_id: str, agent_id: str, request_id: str,
                         actor_id: str, amount_minor: int, approval: PurchaseApproval,
                         now_unix: int) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(request_id, "request_id")
        _id(actor_id, "actor_id")
        amount = _amount(amount_minor, "purchase amount")
        with self._lock:
            nonce_key = self._verify_purchase_approval(
                approval, tenant_id, agent_id, request_id, amount, actor_id, now_unix
            )
            key = (tenant_id, agent_id)
            budget = self._budgets.get(key)
            if budget is None:
                raise OmniFinError("no per-agent budget configured")
            reservation_key = (tenant_id, agent_id, request_id)
            fingerprint = hashlib.sha256(_canonical({
                "kind": "PURCHASE", "amount_minor": amount, "actor_id": actor_id,
                "approver_id": approval.approver_id,
            })).hexdigest()
            prior = self._reservations.get(reservation_key)
            if prior is not None:
                if prior["fingerprint"] != fingerprint or prior["state"] == "RELEASED":
                    raise OmniFinError("purchase request idempotency conflict")
                return dict(prior)
            if nonce_key in self._used_finance_nonces:
                raise OmniFinError("purchase approval replay detected")
            if budget["wallet_revoked"]:
                raise OmniFinError("wallet is revoked; new purchases denied")
            available = budget["limit_minor"] - budget["reserved_minor"] - budget["committed_minor"]
            if amount > available:
                raise OmniFinError("purchase exceeds per-agent spending quota")
            budget["reserved_minor"] += amount
            self._used_finance_nonces.add(nonce_key)
            reservation = {
                "tenant_id": tenant_id, "agent_id": agent_id, "request_id": request_id,
                "kind": "PURCHASE", "amount_minor": amount, "state": "RESERVED",
                "fingerprint": fingerprint, "actor_id": actor_id,
                "approver_id": approval.approver_id,
            }
            self._reservations[reservation_key] = reservation
            return dict(reservation)

    def settle_purchase(self, tenant_id: str, agent_id: str, request_id: str,
                        invoice_ref: str, receipt_sha256: str, now_unix: int) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(request_id, "request_id")
        _id(invoice_ref, "purchase invoice_ref")
        if not isinstance(receipt_sha256, str) or not _SHA.fullmatch(receipt_sha256):
            raise OmniFinError("simulated purchase receipt SHA-256 required")
        if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
            raise OmniFinError("trusted purchase settlement timestamp required")
        key = (tenant_id, agent_id, request_id)
        with self._lock:
            reservation = self._reservations.get(key)
            if reservation is None or reservation["kind"] != "PURCHASE":
                raise OmniFinError("purchase reservation not found")
            if reservation["state"] == "COMMITTED":
                if reservation.get("invoice_ref") != invoice_ref or reservation.get("receipt_sha256") != receipt_sha256:
                    raise OmniFinError("purchase settlement replay conflict")
                return dict(reservation)
            if reservation["state"] != "RESERVED":
                raise OmniFinError("purchase reservation is not committable")
            budget = self._budgets[(tenant_id, agent_id)]
            budget["reserved_minor"] -= reservation["amount_minor"]
            budget["committed_minor"] += reservation["amount_minor"]
            reservation["state"] = "COMMITTED"
            reservation["invoice_ref"] = invoice_ref
            reservation["receipt_sha256"] = receipt_sha256
            reservation["committed_at_unix"] = now_unix
            reservation["settlement_kind"] = "SIMULATED_RECEIPT_NOT_PAYMENT"
            return dict(reservation)

    def release_purchase(self, tenant_id: str, agent_id: str,
                         request_id: str, reason: str) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(request_id, "request_id")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 512:
            raise OmniFinError("purchase release reason required")
        key = (tenant_id, agent_id, request_id)
        with self._lock:
            reservation = self._reservations.get(key)
            if reservation is None or reservation["kind"] != "PURCHASE":
                raise OmniFinError("purchase reservation not found")
            if reservation["state"] == "RELEASED":
                return dict(reservation)
            if reservation["state"] != "RESERVED":
                raise OmniFinError("committed purchase cannot be released")
            self._budgets[(tenant_id, agent_id)]["reserved_minor"] -= reservation["amount_minor"]
            reservation["state"] = "RELEASED"
            reservation["release_reason"] = reason
            return dict(reservation)

    def reserve_metering(self, tenant_id: str, agent_id: str, event_id: str,
                         provider_id: str, metric: str, quantity: int,
                         now_unix: int) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(event_id, "event_id")
        _id(provider_id, "provider_id")
        _id(metric, "metric")
        units = _amount(quantity, "metering quantity")
        rate = self._rates.get((provider_id, metric))
        if rate is None:
            raise OmniFinError("provider metric rate is not configured")
        if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
            raise OmniFinError("trusted metering timestamp required")
        cost = units * rate.price_minor_per_unit
        if cost > _MAX_MINOR:
            raise OmniFinError("metering cost arithmetic overflow")
        with self._lock:
            key = (tenant_id, agent_id)
            budget = self._budgets.get(key)
            if budget is None:
                raise OmniFinError("no per-agent budget configured")
            reservation_key = (tenant_id, agent_id, event_id)
            fingerprint = hashlib.sha256(_canonical({
                "kind": "METERING", "provider_id": provider_id, "metric": metric,
                "quantity": units, "rate_version": rate.rate_version, "cost_minor": cost,
            })).hexdigest()
            prior = self._reservations.get(reservation_key)
            if prior is not None:
                if prior["fingerprint"] != fingerprint or prior["state"] == "RELEASED":
                    raise OmniFinError("metering event idempotency conflict")
                return dict(prior)
            if budget["wallet_revoked"]:
                raise OmniFinError("wallet is revoked; metering denied")
            available = budget["limit_minor"] - budget["reserved_minor"] - budget["committed_minor"]
            if cost > available:
                raise OmniFinError("provider metering exceeds per-agent quota")
            budget["reserved_minor"] += cost
            reservation = {
                "tenant_id": tenant_id, "agent_id": agent_id, "request_id": event_id,
                "kind": "METERING", "amount_minor": cost, "state": "RESERVED",
                "fingerprint": fingerprint, "provider_id": provider_id,
                "metric": metric, "quantity": units, "rate_version": rate.rate_version,
            }
            self._reservations[reservation_key] = reservation
            return dict(reservation)

    def commit_metering(self, tenant_id: str, agent_id: str, event_id: str,
                        invoice_ref: str, outcome_sha256: str, now_unix: int) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(event_id, "event_id")
        _id(invoice_ref, "invoice_ref")
        if not isinstance(outcome_sha256, str) or not _SHA.fullmatch(outcome_sha256):
            raise OmniFinError("meter outcome SHA-256 required")
        if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
            raise OmniFinError("trusted metering timestamp required")
        reservation_key = (tenant_id, agent_id, event_id)
        with self._lock:
            reservation = self._reservations.get(reservation_key)
            if reservation is None or reservation["kind"] != "METERING":
                raise OmniFinError("meter reservation not found")
            event_key = reservation_key
            prior = self._meter_events.get(event_key)
            if prior is not None:
                if prior["invoice_ref"] != invoice_ref or prior["outcome_sha256"] != outcome_sha256:
                    raise OmniFinError("meter receipt commit conflict")
                return dict(prior)
            if reservation["state"] != "RESERVED":
                raise OmniFinError("meter reservation state is not committable")
            budget = self._budgets[(tenant_id, agent_id)]
            budget["reserved_minor"] -= reservation["amount_minor"]
            budget["committed_minor"] += reservation["amount_minor"]
            reservation["state"] = "COMMITTED"
            event = {
                "tenant_id": tenant_id, "agent_id": agent_id, "event_id": event_id,
                "provider_id": reservation["provider_id"], "metric": reservation["metric"],
                "quantity": reservation["quantity"], "rate_version": reservation["rate_version"],
                "amount_minor": reservation["amount_minor"], "invoice_ref": invoice_ref,
                "outcome_sha256": outcome_sha256, "committed_at_unix": now_unix,
                "event_kind": "SIMULATED_PROVIDER_METERING",
            }
            self._meter_events[event_key] = event
            return dict(event)

    def reconcile_invoice(self, tenant_id: str, provider_id: str, invoice_ref: str,
                          lines: tuple[InvoiceLine, ...]) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(provider_id, "provider_id")
        _id(invoice_ref, "invoice_ref")
        if not isinstance(lines, tuple) or not 1 <= len(lines) <= 10000:
            raise OmniFinError("invoice must contain 1..10000 lines")
        with self._lock:
            matching_events = [
                event for event in self._meter_events.values()
                if event["tenant_id"] == tenant_id and event["provider_id"] == provider_id
                and event["invoice_ref"] == invoice_ref
            ]
            expected = {event["event_id"]: event for event in matching_events}
            if len(expected) != len(matching_events):
                raise OmniFinError("invoice event ids are ambiguous across agents")
            if not expected:
                raise OmniFinError("no metering events exist for this provider invoice")
            seen_events: set[str] = set()
            seen_lines: set[str] = set()
            for line in lines:
                if not isinstance(line, InvoiceLine):
                    raise OmniFinError("invalid invoice line")
                _id(line.line_id, "invoice line id")
                _id(line.event_id, "invoice event id")
                _id(line.provider_id, "invoice provider id")
                _amount(line.amount_minor, "invoice amount", allow_zero=True)
                if line.line_id in seen_lines or line.event_id in seen_events:
                    raise OmniFinError("duplicate invoice line or event")
                seen_lines.add(line.line_id)
                seen_events.add(line.event_id)
                event = expected.get(line.event_id)
                if event is None or line.provider_id != provider_id:
                    raise OmniFinError("invoice contains unknown or cross-provider event")
                if line.amount_minor != event["amount_minor"]:
                    raise OmniFinError("invoice amount does not reconcile to metering receipt")
            if seen_events != set(expected):
                raise OmniFinError("invoice is missing one or more metering events")
            total = sum(line.amount_minor for line in lines)
            if total > _MAX_MINOR:
                raise OmniFinError("invoice total exceeds signed 64-bit range")
            digest = hashlib.sha256(_canonical([
                {"line_id": x.line_id, "event_id": x.event_id,
                 "provider_id": x.provider_id, "amount_minor": x.amount_minor}
                for x in sorted(lines, key=lambda x: x.line_id)
            ])).hexdigest()
            key = (tenant_id, provider_id, invoice_ref)
            prior = self._invoice_receipts.get(key)
            if prior is not None:
                if prior["lines_sha256"] != digest:
                    raise OmniFinError("invoice replay differs from reconciled receipt")
                return dict(prior)
            receipt = {
                "tenant_id": tenant_id, "provider_id": provider_id, "invoice_ref": invoice_ref,
                "line_count": len(lines), "total_minor": total,
                "lines_sha256": digest, "status": "RECONCILED_SIMULATION",
                "external_invoice_verified": False,
            }
            self._invoice_receipts[key] = receipt
            return dict(receipt)

    def issue_business_value_approval(self, tenant_id: str, agent_id: str, task_id: str,
                                      value_minor: int, proof_sha256: str,
                                      approver_id: str, expires_at_unix: int,
                                      nonce: str) -> BusinessValueApproval:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        _id(task_id, "task_id")
        value = _amount(value_minor, "business value", allow_zero=True)
        if not isinstance(proof_sha256, str) or not _SHA.fullmatch(proof_sha256):
            raise OmniFinError("business value proof digest required")
        _id(nonce, "value approval nonce")
        _id(approver_id, "business value approver")
        credential = self._finance.get(approver_id)
        if credential is None or credential.role != "FinanceApprover":
            raise OmniFinError("FinanceApprover required for business value attribution")
        if isinstance(expires_at_unix, bool) or not isinstance(expires_at_unix, int) or expires_at_unix <= 0:
            raise OmniFinError("business value approval expiry invalid")
        payload = {
            "approver_id": approver_id, "tenant_id": tenant_id, "agent_id": agent_id,
            "task_id": task_id, "value_minor": value, "proof_sha256": proof_sha256,
            "expires_at_unix": expires_at_unix, "nonce": nonce,
        }
        signature = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        return BusinessValueApproval(**payload, signature_hmac_sha256=signature)

    def record_business_value(self, approval: BusinessValueApproval, now_unix: int) -> dict[str, Any]:
        if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
            raise OmniFinError("trusted business value timestamp required")
        if not isinstance(approval, BusinessValueApproval):
            raise OmniFinError("approved business value record required")
        _id(approval.tenant_id, "tenant_id")
        _id(approval.agent_id, "agent_id")
        _id(approval.task_id, "task_id")
        _id(approval.nonce, "value approval nonce")
        _amount(approval.value_minor, "business value", allow_zero=True)
        if not isinstance(approval.proof_sha256, str) or not _SHA.fullmatch(approval.proof_sha256):
            raise OmniFinError("business value proof SHA-256 invalid")
        _id(approval.approver_id, "business value approver")
        credential = self._finance.get(approval.approver_id)
        if credential is None or credential.role != "FinanceApprover":
            raise OmniFinError("business value approver invalid")
        if isinstance(approval.expires_at_unix, bool) or not isinstance(approval.expires_at_unix, int) or approval.expires_at_unix <= now_unix:
            raise OmniFinError("business value approval expired")
        payload = {
            "approver_id": approval.approver_id, "tenant_id": approval.tenant_id,
            "agent_id": approval.agent_id, "task_id": approval.task_id,
            "value_minor": approval.value_minor, "proof_sha256": approval.proof_sha256,
            "expires_at_unix": approval.expires_at_unix, "nonce": approval.nonce,
        }
        expected = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        if (not isinstance(approval.signature_hmac_sha256, str)
                or not hmac.compare_digest(expected, approval.signature_hmac_sha256)):
            raise OmniFinError("business value approval signature invalid")
        nonce_key = (approval.approver_id, approval.nonce)
        key = (approval.tenant_id, approval.agent_id, approval.task_id)
        with self._lock:
            record = {"value_minor": approval.value_minor, "proof_sha256": approval.proof_sha256,
                      "approver_id": approval.approver_id}
            prior = self._business_values.get(key)
            if prior is not None:
                if prior != record:
                    raise OmniFinError("business value replay conflict")
                return dict(prior)
            if nonce_key in self._used_finance_nonces:
                raise OmniFinError("business value approval replay detected")
            self._business_values[key] = record
            self._used_finance_nonces.add(nonce_key)
            return dict(record)

    def roi_report(self, tenant_id: str, agent_id: str) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        with self._lock:
            budget = self._budgets.get((tenant_id, agent_id))
            if budget is None:
                raise OmniFinError("budget not configured")
            value = sum(record["value_minor"] for (t, a, _), record in self._business_values.items()
                        if t == tenant_id and a == agent_id)
            cost = budget["committed_minor"]
            roi = None if cost == 0 else str(
                ((Decimal(value - cost) / Decimal(cost)) * Decimal(100)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            )
            return {
                "tenant_id": tenant_id, "agent_id": agent_id,
                "committed_cost_minor": cost, "reserved_minor": budget["reserved_minor"],
                "approved_business_value_minor": value, "net_value_minor": value - cost,
                "roi_percent": roi, "method": "(approved_value - committed_cost) / committed_cost * 100",
                "value_source": "FINANCE_APPROVED_FIXTURE_EVIDENCE",
                "production_approved": False,
            }

    def snapshot(self, tenant_id: str, agent_id: str) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        _id(agent_id, "agent_id")
        budget = self._budgets.get((tenant_id, agent_id))
        if budget is None:
            raise OmniFinError("budget not configured")
        return {
            "tenant_id": tenant_id, "agent_id": agent_id,
            "limit_minor": budget["limit_minor"], "reserved_minor": budget["reserved_minor"],
            "committed_minor": budget["committed_minor"],
            "available_minor": budget["limit_minor"] - budget["reserved_minor"] - budget["committed_minor"],
            "wallet_revoked": budget["wallet_revoked"],
            "production_approved": False,
        }
