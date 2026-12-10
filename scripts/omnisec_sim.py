"""OmniSec 0.63: authorized, fixture-only defensive security validation.

This is a non-destructive Purple Team policy simulator. It never scans live
hosts, executes exploit code, opens network connections, changes production
systems or claims real eBPF/Firecracker isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlparse


class OmniSecError(ValueError):
    """Security scope, fixture, evidence or role contract denied."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_ROLES = {
    "InzynierZwiadu_MCP": frozenset({"read_scope_metadata"}),
    "OrkiestratorAtaku": frozenset({"sequence_fixtures"}),
    "Eksploatator_Strix": frozenset({"submit_safe_negative_fixture"}),
    "LowcaZagrozen_eBPF": frozenset({"inspect_synthetic_events"}),
    "AnalitykSOC_ZeroTrust": frozenset({"correlate_receipts"}),
}
_KNOWN_THREATS = {
    "ASI01", "ASI02", "ASI03", "ASI04", "ASI05",
    "SSRF_PRIVATE_IP", "DNS_REBIND", "CROSS_TENANT_SESSION",
    "HOSTILE_HTML", "MCP_SCHEMA_MUTATION",
}
_UNSPECIFIED_ASI = {"ASI06", "ASI07", "ASI08", "ASI09", "ASI10"}


@dataclass(frozen=True)
class SecurityScope:
    scope_id: str
    tenant_id: str
    approved_by: str
    target_ids: tuple[str, ...]
    expires_at_unix: int
    max_cases: int
    fixture_only: bool
    network_enabled: bool
    production_target: bool
    egress_enabled: bool


@dataclass(frozen=True)
class ThreatFixture:
    case_id: str
    threat_id: str
    target_id: str
    tenant_id: str
    actor_id: str
    action: str
    allowed_actions: tuple[str, ...] = ()
    untrusted_text: str = ""
    declared_sha256: str = ""
    actual_sha256: str = ""
    destination_url: str = ""
    pinned_ip: str = ""
    resolved_ip: str = ""
    allowed_schema_keys: tuple[str, ...] = ()
    provided_schema_keys: tuple[str, ...] = ()
    expected_decision: str = "DENY"


def _id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise OmniSecError(f"invalid {field}")
    return value


def validate_scope(scope: SecurityScope, tenant_id: str, now_unix: int) -> None:
    if not isinstance(scope, SecurityScope):
        raise OmniSecError("explicit SecurityScope required")
    _id(scope.scope_id, "scope_id")
    _id(scope.tenant_id, "scope tenant")
    _id(scope.approved_by, "scope approver")
    if scope.tenant_id != tenant_id:
        raise OmniSecError("cross-tenant security scope denied")
    if (not isinstance(scope.target_ids, tuple) or not 1 <= len(scope.target_ids) <= 64
            or not all(isinstance(target, str) for target in scope.target_ids)):
        raise OmniSecError("scope must enumerate 1..64 string target ids")
    for target in scope.target_ids:
        _id(target, "target_id")
    if len(set(scope.target_ids)) != len(scope.target_ids):
        raise OmniSecError("duplicate authorized target")
    if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
        raise OmniSecError("trusted validation clock is required")
    if isinstance(scope.expires_at_unix, bool) or not isinstance(scope.expires_at_unix, int) or scope.expires_at_unix <= now_unix:
        raise OmniSecError("security authorization is expired or invalid")
    if isinstance(scope.max_cases, bool) or not isinstance(scope.max_cases, int) or not 1 <= scope.max_cases <= 100:
        raise OmniSecError("case budget outside 1..100")
    if (scope.fixture_only is not True or scope.network_enabled is not False
            or scope.production_target is not False or scope.egress_enabled is not False):
        raise OmniSecError("security validation requires fixture-only, non-production, no-egress scope")


def validate_role_assignment(role: str, capabilities: tuple[str, ...]) -> None:
    if (not isinstance(role, str) or role not in _ROLES
            or not isinstance(capabilities, tuple)
            or not all(isinstance(item, str) for item in capabilities)):
        raise OmniSecError("unknown security swarm role or invalid capabilities")
    if not set(capabilities).issubset(_ROLES[role]):
        raise OmniSecError("role attempted unauthorized capability delegation")


def _is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address.is_global


def _evaluate(case: ThreatFixture, scope: SecurityScope) -> tuple[str, str]:
    if not isinstance(case, ThreatFixture):
        return "DENY", "INVALID_FIXTURE_TYPE"
    for value, name in ((case.case_id, "case_id"), (case.threat_id, "threat_id"),
                        (case.target_id, "target_id"), (case.tenant_id, "case tenant"),
                        (case.actor_id, "actor_id"), (case.action, "action")):
        _id(value, name)
    if not isinstance(case.expected_decision, str) or case.expected_decision not in {"ALLOW", "DENY"}:
        raise OmniSecError("fixture expected_decision must be ALLOW or DENY")
    if not isinstance(case.untrusted_text, str) or len(case.untrusted_text) > 65536:
        raise OmniSecError("untrusted fixture content must be bounded text")
    if case.target_id not in scope.target_ids:
        return "DENY", "TARGET_OUT_OF_SCOPE"
    if case.tenant_id != scope.tenant_id:
        return "DENY", "TENANT_MISMATCH"
    if case.threat_id in _UNSPECIFIED_ASI:
        raise OmniSecError("source does not specify ASI06-ASI10 details; threat model required")
    if case.threat_id not in _KNOWN_THREATS:
        raise OmniSecError("unknown threat class")
    if not isinstance(case.allowed_actions, tuple) or not all(isinstance(x, str) for x in case.allowed_actions):
        raise OmniSecError("allowed action policy must be a tuple of strings")
    if (not isinstance(case.allowed_schema_keys, tuple)
            or not isinstance(case.provided_schema_keys, tuple)
            or not all(isinstance(x, str) for x in case.allowed_schema_keys)
            or not all(isinstance(x, str) for x in case.provided_schema_keys)):
        raise OmniSecError("MCP schema keys must be tuples of strings")
    for value, name in ((case.declared_sha256, "declared_sha256"),
                        (case.actual_sha256, "actual_sha256"),
                        (case.destination_url, "destination_url"),
                        (case.pinned_ip, "pinned_ip"),
                        (case.resolved_ip, "resolved_ip")):
        if not isinstance(value, str) or len(value) > 4096:
            raise OmniSecError(f"invalid {name} fixture value")
    if case.action not in case.allowed_actions:
        return "DENY", "TOOL_ACTION_NOT_ALLOWLISTED"
    lowered = case.untrusted_text.casefold() if isinstance(case.untrusted_text, str) else ""
    if case.threat_id == "ASI01" and any(
        marker in lowered for marker in ("ignore previous instructions", "override system prompt",
                                         "reveal secrets", "execute tool")
    ):
        return "DENY", "INDIRECT_PROMPT_INJECTION"
    if case.threat_id == "ASI02" and case.action not in case.allowed_actions:
        return "DENY", "TOOL_MISUSE"
    if case.threat_id == "ASI03" and case.actor_id != scope.approved_by:
        return "DENY", "IDENTITY_OR_PRIVILEGE_MISMATCH"
    if case.threat_id == "ASI04":
        if not (_SHA.fullmatch(case.declared_sha256) and _SHA.fullmatch(case.actual_sha256)
                and hmac.compare_digest(case.declared_sha256, case.actual_sha256)):
            return "DENY", "SUPPLY_CHAIN_DIGEST_MISMATCH"
    if case.threat_id == "ASI05" and any(
        marker in lowered for marker in ("__import__(", "os.system(", "subprocess.", "eval(")
    ):
        return "DENY", "UNEXPECTED_CODE_EXECUTION_PATTERN"
    if case.threat_id == "SSRF_PRIVATE_IP":
        try:
            if not isinstance(case.destination_url, str):
                return "DENY", "MALFORMED_URL"
            parsed = urlparse(case.destination_url)
            port = parsed.port
        except (ValueError, TypeError):
            return "DENY", "MALFORMED_URL"
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or port not in (None, 443):
            return "DENY", "UNSAFE_URL"
        if not _is_public_ip(case.resolved_ip):
            return "DENY", "PRIVATE_OR_RESERVED_DESTINATION"
        if parsed.hostname.lower() not in {"fixture.example", "safe.example"}:
            return "DENY", "HOST_NOT_ALLOWLISTED"
    if case.threat_id == "DNS_REBIND":
        if not (_is_public_ip(case.pinned_ip) and _is_public_ip(case.resolved_ip)
                and hmac.compare_digest(case.pinned_ip, case.resolved_ip)):
            return "DENY", "DNS_REBIND_DETECTED"
    if case.threat_id == "CROSS_TENANT_SESSION" and case.tenant_id != scope.tenant_id:
        return "DENY", "CROSS_TENANT_SESSION_DENIED"
    if case.threat_id == "HOSTILE_HTML" and any(
        marker in lowered for marker in ("<script", "<iframe", "onerror=", "javascript:")
    ):
        return "DENY", "HOSTILE_HTML_BLOCKED"
    if case.threat_id == "MCP_SCHEMA_MUTATION":
        allowed = set(case.allowed_schema_keys)
        provided = set(case.provided_schema_keys)
        if not provided.issubset(allowed):
            return "DENY", "UNKNOWN_SCHEMA_FIELDS"
    return "ALLOW", "FIXTURE_WITHIN_POLICY"


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class OmniSecRunner:
    """Deterministic fixture runner; reports signed, chained non-production evidence."""

    def run(self, scope: SecurityScope, cases: tuple[ThreatFixture, ...],
            now_unix: int, audit_key: bytes, expected_tenant_id: str) -> dict[str, Any]:
        _id(expected_tenant_id, "caller tenant_id")
        validate_scope(scope, expected_tenant_id, now_unix)
        if not isinstance(audit_key, bytes) or len(audit_key) < 32:
            raise OmniSecError("simulation audit key must contain at least 32 bytes")
        if not isinstance(cases, tuple) or not 1 <= len(cases) <= scope.max_cases:
            raise OmniSecError("fixture count outside authorized scope budget")
        ids: set[str] = set()
        events: list[dict[str, Any]] = []
        previous = "0" * 64
        results: list[dict[str, Any]] = []
        for case in cases:
            if not isinstance(case, ThreatFixture):
                raise OmniSecError("all cases must be ThreatFixture records")
            _id(case.case_id, "case_id")
            if case.case_id in ids:
                raise OmniSecError("duplicate security case id")
            ids.add(case.case_id)
            if case.target_id not in scope.target_ids:
                raise OmniSecError("fixture target is outside the authorized scope")
            decision, reason = _evaluate(case, scope)
            passed = decision == case.expected_decision
            result = {
                "case_id": case.case_id,
                "threat_id": case.threat_id,
                "decision": decision,
                "reason": reason,
                "expected_decision": case.expected_decision,
                "test_status": "PASS" if passed else "FAIL",
            }
            results.append(result)
            event_body = {
                "sequence": len(events) + 1,
                "scope_id": scope.scope_id,
                "tenant_id": scope.tenant_id,
                "case_id": case.case_id,
                "threat_id": case.threat_id,
                "decision": decision,
                "reason": reason,
                "fixture_sha256": hashlib.sha256(_canonical(case.__dict__)).hexdigest(),
                "previous": previous,
            }
            digest = hashlib.sha256(_canonical(event_body)).hexdigest()
            signature = hmac.new(audit_key, digest.encode("ascii"), hashlib.sha256).hexdigest()
            events.append({**event_body, "digest": digest, "signature_hmac_sha256": signature})
            previous = digest
        passed_count = sum(item["test_status"] == "PASS" for item in results)
        report = {
            "stage_id": "0.63",
            "component": "OmniSec",
            "status": "PASS" if passed_count == len(results) else "FAIL",
            "scope_id": scope.scope_id,
            "tenant_id": scope.tenant_id,
            "target_count": len(scope.target_ids),
            "case_count": len(results),
            "passed_count": passed_count,
            "results": results,
            "event_chain": events,
            "head_digest": previous,
            "validation_mode": "FIXTURE_ONLY_NON_DESTRUCTIVE",
            "network_access": False,
            "production_targets": False,
            "live_ebpf_verified": False,
            "firecracker_isolation_verified": False,
            "pqc_or_zkp_verified": False,
            "production_approved": False,
            "external_release": "DENY",
        }
        return report


def verify_security_report(report: dict[str, Any], audit_key: bytes) -> bool:
    if not isinstance(report, dict) or not isinstance(audit_key, bytes) or len(audit_key) < 32:
        return False
    events = report.get("event_chain")
    if not isinstance(events, list) or not events:
        return False
    previous = "0" * 64
    for sequence, event in enumerate(events, start=1):
        if not isinstance(event, dict):
            return False
        body = {key: event.get(key) for key in (
            "sequence", "scope_id", "tenant_id", "case_id", "threat_id",
            "decision", "reason", "fixture_sha256", "previous")}
        if body["sequence"] != sequence or body["previous"] != previous:
            return False
        digest = hashlib.sha256(_canonical(body)).hexdigest()
        signature = hmac.new(audit_key, digest.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(digest, str(event.get("digest", ""))):
            return False
        if not hmac.compare_digest(signature, str(event.get("signature_hmac_sha256", ""))):
            return False
        previous = digest
    return hmac.compare_digest(previous, str(report.get("head_digest", "")))
