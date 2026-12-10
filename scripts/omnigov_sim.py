"""OmniGov 0.64: approval control plane and tamper-evident policy simulation.

HMAC is used only as a deterministic test adapter. This is not a production
KMS, legal signature, PQC implementation or zero-knowledge proof system.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import threading
from typing import Any


class OmniGovError(ValueError):
    """Governance intent, approval, policy or journal integrity denied."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_APPROVAL_LIFETIME = 900


@dataclass(frozen=True)
class GovernanceIntent:
    tenant_id: str
    actor_id: str
    action: str
    resource_id: str
    request_id: str
    amount_minor: int
    risk_level: int
    manual_override: bool = False


@dataclass(frozen=True)
class ApproverCredential:
    approver_id: str
    role: str
    key: bytes


@dataclass(frozen=True)
class ApprovalToken:
    approver_id: str
    role: str
    intent_sha256: str
    issued_at_unix: int
    expires_at_unix: int
    nonce: str
    signature_hmac_sha256: str


@dataclass(frozen=True)
class PolicyRule:
    action: str
    allowed: bool
    max_amount_minor: int
    max_risk_level: int
    approver_roles: tuple[str, ...]
    quorum: int
    allow_manual_override: bool = False


@dataclass(frozen=True)
class PqcCapabilities:
    ml_kem_profile: str
    ml_dsa_profile: str
    provider_verified: bool
    handshake_negotiated: bool
    downgrade_protection: bool


def _id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise OmniGovError(f"invalid {field}")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _intent_payload(intent: GovernanceIntent) -> dict[str, Any]:
    return {
        "tenant_id": intent.tenant_id,
        "actor_id": intent.actor_id,
        "action": intent.action,
        "resource_id": intent.resource_id,
        "request_id": intent.request_id,
        "amount_minor": intent.amount_minor,
        "risk_level": intent.risk_level,
        "manual_override": intent.manual_override,
    }


def intent_digest(intent: GovernanceIntent) -> str:
    if not isinstance(intent, GovernanceIntent):
        raise OmniGovError("typed GovernanceIntent required")
    _id(intent.tenant_id, "tenant_id")
    _id(intent.actor_id, "actor_id")
    _id(intent.action, "action")
    _id(intent.resource_id, "resource_id")
    _id(intent.request_id, "request_id")
    if isinstance(intent.amount_minor, bool) or not isinstance(intent.amount_minor, int) or intent.amount_minor < 0:
        raise OmniGovError("amount must be non-negative minor units")
    if isinstance(intent.risk_level, bool) or not isinstance(intent.risk_level, int) or not 0 <= intent.risk_level <= 4:
        raise OmniGovError("risk_level outside 0..4")
    if not isinstance(intent.manual_override, bool):
        raise OmniGovError("manual_override must be boolean")
    return hashlib.sha256(_canonical(_intent_payload(intent))).hexdigest()


def validate_pqc_capabilities(capabilities: PqcCapabilities) -> tuple[bool, str]:
    if not isinstance(capabilities, PqcCapabilities):
        return False, "PQC_CAPABILITY_UNAVAILABLE"
    if (capabilities.ml_kem_profile != "FIPS203-ML-KEM-768"
            or capabilities.ml_dsa_profile != "FIPS204-ML-DSA-65"
            or capabilities.provider_verified is not True
            or capabilities.handshake_negotiated is not True
            or capabilities.downgrade_protection is not True):
        return False, "PQC_NEGOTIATION_OR_DOWNGRADE_GATE_FAILED"
    return True, "PQC_ADAPTER_CLAIM_ACCEPTED_NOT_CRYPTOGRAPHICALLY_VERIFIED"


class GovernanceEngine:
    """Thread-safe policy gate with approval tokens and a chained audit journal."""

    def __init__(self, credentials: tuple[ApproverCredential, ...],
                 rules: tuple[PolicyRule, ...], journal_key: bytes,
                 pqc: PqcCapabilities | None = None) -> None:
        if not isinstance(journal_key, bytes) or len(journal_key) < 32:
            raise OmniGovError("simulation journal key must contain at least 32 bytes")
        self._credentials: dict[str, ApproverCredential] = {}
        for credential in credentials:
            if not isinstance(credential, ApproverCredential):
                raise OmniGovError("invalid approver credential")
            _id(credential.approver_id, "approver_id")
            _id(credential.role, "approver_role")
            if not isinstance(credential.key, bytes) or len(credential.key) < 32:
                raise OmniGovError("approver key is too short")
            if credential.approver_id in self._credentials:
                raise OmniGovError("duplicate approver identity")
            self._credentials[credential.approver_id] = credential
        self._rules: dict[str, PolicyRule] = {}
        for rule in rules:
            if not isinstance(rule, PolicyRule):
                raise OmniGovError("invalid policy rule")
            _id(rule.action, "policy action")
            if rule.action in self._rules:
                raise OmniGovError("duplicate policy rule")
            if (isinstance(rule.max_amount_minor, bool) or not isinstance(rule.max_amount_minor, int)
                    or rule.max_amount_minor < 0):
                raise OmniGovError("policy amount cap invalid")
            if (isinstance(rule.max_risk_level, bool) or not isinstance(rule.max_risk_level, int)
                    or not 0 <= rule.max_risk_level <= 4):
                raise OmniGovError("policy risk cap invalid")
            if (not isinstance(rule.approver_roles, tuple) or len(set(rule.approver_roles)) != len(rule.approver_roles)
                    or not all(isinstance(role, str) and _ID.fullmatch(role) for role in rule.approver_roles)):
                raise OmniGovError("approval roles invalid")
            if isinstance(rule.quorum, bool) or not isinstance(rule.quorum, int) or not 0 <= rule.quorum <= 5:
                raise OmniGovError("approval quorum outside 0..5")
            if not isinstance(rule.allowed, bool) or not isinstance(rule.allow_manual_override, bool):
                raise OmniGovError("policy switches must be boolean")
            if rule.quorum > len(rule.approver_roles):
                raise OmniGovError("quorum exceeds distinct permitted roles")
            self._rules[rule.action] = rule
        self._journal_key = journal_key
        self._pqc = pqc
        self._journal: list[dict[str, Any]] = []
        self._requests: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        self._used_approval_nonces: set[tuple[str, str]] = set()
        self._lock = threading.RLock()

    def issue_simulated_approval(self, intent: GovernanceIntent, approver_id: str,
                                 issued_at_unix: int, expires_at_unix: int,
                                 nonce: str) -> ApprovalToken:
        """Test-only signer adapter; production keys must never be exposed to this service."""
        digest = intent_digest(intent)
        _id(approver_id, "approver_id")
        _id(nonce, "approval nonce")
        credential = self._credentials.get(approver_id)
        if credential is None:
            raise OmniGovError("approver identity not registered")
        if (isinstance(issued_at_unix, bool) or not isinstance(issued_at_unix, int)
                or isinstance(expires_at_unix, bool) or not isinstance(expires_at_unix, int)
                or issued_at_unix <= 0 or expires_at_unix <= issued_at_unix
                or expires_at_unix - issued_at_unix > _MAX_APPROVAL_LIFETIME):
            raise OmniGovError("approval lifetime outside 1..900 seconds")
        payload = {
            "approver_id": approver_id, "role": credential.role, "intent_sha256": digest,
            "issued_at_unix": issued_at_unix, "expires_at_unix": expires_at_unix, "nonce": nonce,
        }
        signature = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
        return ApprovalToken(**payload, signature_hmac_sha256=signature)

    def evaluate(self, intent: GovernanceIntent, approvals: tuple[ApprovalToken, ...],
                 trusted_now_unix: int, require_pqc: bool = False) -> dict[str, Any]:
        digest = intent_digest(intent)
        if isinstance(trusted_now_unix, bool) or not isinstance(trusted_now_unix, int) or trusted_now_unix <= 0:
            raise OmniGovError("trusted server time is required")
        if not isinstance(approvals, tuple) or len(approvals) > 5:
            raise OmniGovError("approval token set outside 0..5")
        if not isinstance(require_pqc, bool):
            raise OmniGovError("require_pqc must be boolean")
        request_key = (intent.tenant_id, intent.request_id)
        with self._lock:
            prior = self._requests.get(request_key)
            if prior is not None:
                if prior[0] != digest:
                    raise OmniGovError("request id reused for a different intent")
                if prior[1]["status"] == "ALLOW":
                    return json.loads(json.dumps(prior[1]))
                # A DENY is a non-terminal preflight result. The same intent can be
                # re-evaluated with fresh, valid approvals; no external effect occurred.
            reason = "POLICY_ALLOW"
            rule = self._rules.get(intent.action)
            if rule is None or rule.allowed is not True:
                reason = "ACTION_NOT_ALLOWLISTED"
            elif intent.amount_minor > rule.max_amount_minor:
                reason = "AMOUNT_LIMIT_EXCEEDED"
            elif intent.risk_level > rule.max_risk_level:
                reason = "RISK_LIMIT_EXCEEDED"
            elif intent.manual_override and not rule.allow_manual_override:
                reason = "MANUAL_OVERRIDE_NOT_PERMITTED"
            elif require_pqc and not validate_pqc_capabilities(self._pqc)[0]:
                reason = "PQC_REQUIRED_BUT_UNAVAILABLE"
            valid_approvers: list[str] = []
            valid_roles: list[str] = []
            approval_nonces: list[tuple[str, str]] = []
            if reason == "POLICY_ALLOW":
                for token in approvals:
                    if not isinstance(token, ApprovalToken):
                        reason = "INVALID_APPROVAL_TOKEN"
                        break
                    try:
                        _id(token.approver_id, "approval approver_id")
                        _id(token.role, "approval role")
                        _id(token.nonce, "approval nonce")
                    except OmniGovError:
                        reason = "INVALID_APPROVAL_TOKEN"
                        break
                    if not isinstance(token.intent_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", token.intent_sha256):
                        reason = "INVALID_APPROVAL_TOKEN"
                        break
                    credential = self._credentials.get(token.approver_id)
                    if credential is None or token.role != credential.role:
                        reason = "UNKNOWN_APPROVER_OR_ROLE_MISMATCH"
                        break
                    if token.approver_id == intent.actor_id:
                        reason = "MAKER_CHECKER_SEPARATION_VIOLATION"
                        break
                    if token.role not in rule.approver_roles:
                        reason = "APPROVER_ROLE_NOT_PERMITTED"
                        break
                    if (not isinstance(token.issued_at_unix, int) or isinstance(token.issued_at_unix, bool)
                            or not isinstance(token.expires_at_unix, int) or isinstance(token.expires_at_unix, bool)
                            or token.issued_at_unix <= 0 or token.intent_sha256 != digest
                            or token.issued_at_unix > trusted_now_unix
                            or token.expires_at_unix <= trusted_now_unix
                            or token.expires_at_unix - token.issued_at_unix > _MAX_APPROVAL_LIFETIME):
                        reason = "APPROVAL_SCOPE_OR_EXPIRY_INVALID"
                        break
                    payload = {
                        "approver_id": token.approver_id, "role": token.role,
                        "intent_sha256": token.intent_sha256,
                        "issued_at_unix": token.issued_at_unix,
                        "expires_at_unix": token.expires_at_unix, "nonce": token.nonce,
                    }
                    expected = hmac.new(credential.key, _canonical(payload), hashlib.sha256).hexdigest()
                    if (not isinstance(token.signature_hmac_sha256, str)
                            or not hmac.compare_digest(expected, token.signature_hmac_sha256)):
                        reason = "APPROVAL_SIGNATURE_INVALID"
                        break
                    nonce_key = (token.approver_id, token.nonce)
                    if nonce_key in self._used_approval_nonces or nonce_key in approval_nonces:
                        reason = "APPROVAL_REPLAY_DETECTED"
                        break
                    valid_approvers.append(token.approver_id)
                    valid_roles.append(token.role)
                    approval_nonces.append(nonce_key)
                if reason == "POLICY_ALLOW":
                    if len(set(valid_approvers)) != len(valid_approvers) or len(set(valid_roles)) != len(valid_roles):
                        reason = "DUPLICATE_APPROVER_OR_ROLE"
                    elif len(valid_approvers) < rule.quorum:
                        reason = "APPROVAL_QUORUM_MISSING"
                if reason == "POLICY_ALLOW" and intent.manual_override:
                    if (len(valid_approvers) < 2 or intent.actor_id in valid_approvers
                            or len(set(valid_roles)) < 2):
                        reason = "MANUAL_OVERRIDE_REQUIRES_DUAL_CONTROL"
            decision = "ALLOW" if reason == "POLICY_ALLOW" else "DENY"
            event_body = {
                "sequence": len(self._journal) + 1,
                "tenant_id": intent.tenant_id,
                "actor_id": intent.actor_id,
                "request_id": intent.request_id,
                "action": intent.action,
                "intent_sha256": digest,
                "decision": decision,
                "reason": reason,
                "approval_ids": sorted(valid_approvers),
                "previous": self._journal[-1]["digest"] if self._journal else "0" * 64,
            }
            event_digest = hashlib.sha256(_canonical(event_body)).hexdigest()
            event_signature = hmac.new(self._journal_key, event_digest.encode("ascii"), hashlib.sha256).hexdigest()
            event = {**event_body, "digest": event_digest, "signature_hmac_sha256": event_signature}
            self._journal.append(event)
            if decision == "ALLOW":
                self._used_approval_nonces.update(approval_nonces)
            report = {
                "stage_id": "0.64",
                "component": "OmniGov",
                "status": decision,
                "reason": reason,
                "tenant_id": intent.tenant_id,
                "request_id": intent.request_id,
                "intent_sha256": digest,
                "approvals_used": valid_approvers if decision == "ALLOW" else [],
                "journal_sequence": event_body["sequence"],
                "journal_digest": event_digest,
                "crypto_mode": "SIMULATION_HMAC_NOT_PRODUCTION_SIGNATURE",
                "pqc_status": validate_pqc_capabilities(self._pqc)[1] if self._pqc is not None else "PQC_NOT_CONFIGURED",
                "zkp_status": "NOT_IMPLEMENTED",
                "deployment_type": "simulation_only",
                "production_approved": False,
                "external_effect": "NOT_EXECUTED",
            }
            self._requests[request_key] = (digest, report)
            return json.loads(json.dumps(report))

    def verify_journal(self, entries: tuple[dict[str, Any], ...] | None = None) -> bool:
        """Verify the internal journal or an exported snapshot without trusting it."""
        with self._lock:
            source = tuple(self._journal) if entries is None else entries
            if not isinstance(source, tuple):
                return False
            previous = "0" * 64
            for sequence, event in enumerate(source, start=1):
                if not isinstance(event, dict):
                    return False
                expected_keys = {
                    "sequence", "tenant_id", "actor_id", "request_id", "action",
                    "intent_sha256", "decision", "reason", "approval_ids", "previous",
                    "digest", "signature_hmac_sha256",
                }
                if set(event) != expected_keys:
                    return False
                body = {key: event[key] for key in (
                    "sequence", "tenant_id", "actor_id", "request_id", "action",
                    "intent_sha256", "decision", "reason", "approval_ids", "previous")}
                if (isinstance(body["sequence"], bool) or not isinstance(body["sequence"], int)
                        or body["sequence"] != sequence or body["previous"] != previous
                        or not isinstance(body["approval_ids"], list)
                        or not all(isinstance(item, str) for item in body["approval_ids"])
                        or not isinstance(body["tenant_id"], str)
                        or not isinstance(body["actor_id"], str)
                        or not isinstance(body["request_id"], str)
                        or not isinstance(body["action"], str)
                        or not isinstance(body["decision"], str)
                        or body["decision"] not in {"ALLOW", "DENY"}
                        or not isinstance(body["reason"], str)
                        or not isinstance(body["intent_sha256"], str)
                        or not re.fullmatch(r"[0-9a-f]{64}", body["intent_sha256"])):
                    return False
                digest = hashlib.sha256(_canonical(body)).hexdigest()
                signature = hmac.new(self._journal_key, digest.encode("ascii"), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(digest, event.get("digest", "")):
                    return False
                if not hmac.compare_digest(signature, event.get("signature_hmac_sha256", "")):
                    return False
                previous = digest
            return True

    def journal_snapshot(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(json.loads(json.dumps(item)) for item in self._journal)
