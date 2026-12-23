"""OmniPhys 0.66 deterministic physical-action safety simulator.

This module models authorization and safe-state decisions only. It never opens
hardware devices, sends Zenoh commands, launches processes, or actuates motors.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import hmac
import json
import re
import threading
from typing import FrozenSet

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_MAX_TTL_SECONDS = 30
_MAX_CLOCK_SKEW_SECONDS = 2


class Decision(str, Enum):
    ALLOW_SIMULATION = "ALLOW_SIMULATION"
    DENY = "DENY"


class DenyReason(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    DEVICE_UNAUTHENTICATED = "DEVICE_UNAUTHENTICATED"
    TENANT_MISMATCH = "TENANT_MISMATCH"
    PHYSICAL_PERMISSION_MISSING = "PHYSICAL_PERMISSION_MISSING"
    EXPIRED_CAPABILITY = "EXPIRED_CAPABILITY"
    INVALID_CAPABILITY = "INVALID_CAPABILITY"
    REPLAY = "REPLAY"
    ESTOP_LATCHED = "ESTOP_LATCHED"
    WATCHDOG_EXPIRED = "WATCHDOG_EXPIRED"
    INTERLOCK_OPEN = "INTERLOCK_OPEN"
    OFFLINE = "OFFLINE"
    DEVICE_FAULT = "DEVICE_FAULT"


@dataclass(frozen=True)
class DeviceIdentity:
    device_id: str
    tenant_id: str
    authenticated: bool
    credential_digest: str
    identity_signature: str


@dataclass(frozen=True)
class PhysicalCapability:
    tenant_id: str
    actor_id: str
    device_id: str
    actions: FrozenSet[str]
    issued_at: int
    expires_at: int
    nonce: str
    signature: str


@dataclass(frozen=True)
class SafetySnapshot:
    estop_latched: bool
    watchdog_last_heartbeat: int
    watchdog_timeout_seconds: int
    interlocks: tuple[tuple[str, bool], ...]
    online: bool
    device_fault: bool = False


@dataclass(frozen=True)
class PhysicalCommand:
    command_id: str
    tenant_id: str
    actor_id: str
    device_id: str
    action: str
    issued_at: int
    capability: PhysicalCapability


@dataclass(frozen=True)
class Evaluation:
    decision: Decision
    reason: str
    command_digest: str | None = None
    simulated_safe_state: str = "SAFE_STOP"


@dataclass
class OmniPhysSimulator:
    """Fail-closed reference model; replay state is process-local."""

    _capability_signing_key: bytes
    _identity_verification_key: bytes
    consumed_nonces: set[str] = field(default_factory=set)
    consumed_commands: dict[str, str] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self._capability_signing_key, bytes) or len(self._capability_signing_key) < 32:
            raise ValueError("capability signing key must contain at least 32 bytes")
        if (not isinstance(self._identity_verification_key, bytes)
            or len(self._identity_verification_key) < 32
            or hmac.compare_digest(self._capability_signing_key, self._identity_verification_key)):
            raise ValueError("identity verification key must be at least 32 bytes and distinct")

    @staticmethod
    def _valid_id(value: str) -> bool:
        return isinstance(value, str) and _ID.fullmatch(value) is not None

    @staticmethod
    def _capability_payload(
        tenant_id: str, actor_id: str, device_id: str, actions: FrozenSet[str],
        issued_at: int, expires_at: int, nonce: str
    ) -> bytes:
        body = {
            "actions": sorted(actions),
            "actor_id": actor_id,
            "device_id": device_id,
            "expires_at": expires_at,
            "issued_at": issued_at,
            "nonce": nonce,
            "tenant_id": tenant_id,
            "version": 1,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()

    @staticmethod
    def _identity_payload(tenant_id: str, device_id: str, credential_digest: str) -> bytes:
        return (
            "ocaf-omni-phys-device-identity-v1\n"
            f"{tenant_id}\n{device_id}\n{credential_digest}"
        ).encode("ascii")

    def issue_device_identity(
        self, device_id: str, tenant_id: str, credential_digest: str
    ) -> DeviceIdentity:
        if (not self._valid_id(device_id) or not self._valid_id(tenant_id)
            or not isinstance(credential_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", credential_digest)):
            raise ValueError("invalid device identity claim")
        payload = self._identity_payload(tenant_id, device_id, credential_digest)
        signature = hmac.new(
            self._identity_verification_key, payload, hashlib.sha256
        ).hexdigest()
        return DeviceIdentity(device_id, tenant_id, True, credential_digest, signature)

    def issue_capability(
        self, tenant_id: str, actor_id: str, device_id: str,
        actions: FrozenSet[str], issued_at: int, expires_at: int, nonce: str
    ) -> PhysicalCapability:
        if not all(map(self._valid_id, (tenant_id, actor_id, device_id, nonce))):
            raise ValueError("invalid capability identity")
        if not actions or len(actions) > 16 or not all(self._valid_id(a) for a in actions):
            raise ValueError("invalid physical action scope")
        if type(issued_at) is not int or type(expires_at) is not int:
            raise ValueError("capability times must be integers")
        if issued_at <= 0 or expires_at <= issued_at or expires_at - issued_at > _MAX_TTL_SECONDS:
            raise ValueError("capability lifetime outside policy")
        payload = self._capability_payload(
            tenant_id, actor_id, device_id, actions, issued_at, expires_at, nonce
        )
        signature = hmac.new(self._capability_signing_key, payload, hashlib.sha256).hexdigest()
        return PhysicalCapability(
            tenant_id, actor_id, device_id, frozenset(actions),
            issued_at, expires_at, nonce, signature
        )

    def evaluate(
        self, command: PhysicalCommand, identity: DeviceIdentity,
        safety: SafetySnapshot, *, now: int
    ) -> Evaluation:
        with self._lock:
            return self._evaluate_locked(command, identity, safety, now=now)

    def _evaluate_locked(
        self, command: PhysicalCommand, identity: DeviceIdentity,
        safety: SafetySnapshot, *, now: int
    ) -> Evaluation:
        def deny(reason: DenyReason) -> Evaluation:
            return Evaluation(Decision.DENY, reason.value)

        if type(now) is not int or now <= 0:
            return deny(DenyReason.INVALID_INPUT)
        if not isinstance(command, PhysicalCommand) or not isinstance(identity, DeviceIdentity) or not isinstance(safety, SafetySnapshot):
            return deny(DenyReason.INVALID_INPUT)
        if type(safety.estop_latched) is not bool or type(safety.online) is not bool or type(safety.device_fault) is not bool:
            return deny(DenyReason.INVALID_INPUT)
        if not isinstance(command.capability, PhysicalCapability):
            return deny(DenyReason.INVALID_CAPABILITY)
        if not all(self._valid_id(v) for v in (
            command.command_id, command.tenant_id, command.actor_id,
            command.device_id, command.action, identity.device_id,
            identity.tenant_id
        )) or not _sha256_hex(identity.credential_digest):
            return deny(DenyReason.INVALID_INPUT)
        if type(command.issued_at) is not int or command.issued_at <= 0:
            return deny(DenyReason.INVALID_INPUT)
        if command.issued_at > now + _MAX_CLOCK_SKEW_SECONDS or now - command.issued_at > _MAX_TTL_SECONDS:
            return deny(DenyReason.EXPIRED_CAPABILITY)
        if command.device_id != identity.device_id or command.tenant_id != identity.tenant_id:
            return deny(DenyReason.TENANT_MISMATCH)
        if identity.authenticated is not True or not _sha256_hex(identity.identity_signature):
            return deny(DenyReason.DEVICE_UNAUTHENTICATED)
        identity_payload = self._identity_payload(
            identity.tenant_id, identity.device_id, identity.credential_digest
        )
        expected_identity_signature = hmac.new(
            self._identity_verification_key, identity_payload, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_identity_signature, identity.identity_signature):
            return deny(DenyReason.DEVICE_UNAUTHENTICATED)
        cap = command.capability
        if not isinstance(cap.actions, frozenset) or not cap.actions or len(cap.actions) > 16 or not all(self._valid_id(a) for a in cap.actions):
            return deny(DenyReason.INVALID_CAPABILITY)
        if (
            cap.tenant_id != command.tenant_id
            or cap.actor_id != command.actor_id
            or cap.device_id != command.device_id
            or command.action not in cap.actions
        ):
            return deny(DenyReason.PHYSICAL_PERMISSION_MISSING)
        if not self._valid_id(cap.nonce) or not cap.signature:
            return deny(DenyReason.INVALID_CAPABILITY)
        if type(cap.issued_at) is not int or type(cap.expires_at) is not int:
            return deny(DenyReason.INVALID_CAPABILITY)
        if cap.issued_at > now + _MAX_CLOCK_SKEW_SECONDS or cap.expires_at <= now:
            return deny(DenyReason.EXPIRED_CAPABILITY)
        if cap.expires_at - cap.issued_at > _MAX_TTL_SECONDS:
            return deny(DenyReason.INVALID_CAPABILITY)
        payload = self._capability_payload(
            cap.tenant_id, cap.actor_id, cap.device_id, cap.actions,
            cap.issued_at, cap.expires_at, cap.nonce
        )
        expected = hmac.new(self._capability_signing_key, payload, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, cap.signature):
            return deny(DenyReason.INVALID_CAPABILITY)
        if cap.nonce in self.consumed_nonces or command.command_id in self.consumed_commands:
            return deny(DenyReason.REPLAY)
        if safety.estop_latched:
            return deny(DenyReason.ESTOP_LATCHED)
        if (
            type(safety.watchdog_last_heartbeat) is not int
            or type(safety.watchdog_timeout_seconds) is not int
            or safety.watchdog_timeout_seconds <= 0
            or now - safety.watchdog_last_heartbeat > safety.watchdog_timeout_seconds
            or safety.watchdog_last_heartbeat > now + _MAX_CLOCK_SKEW_SECONDS
        ):
            return deny(DenyReason.WATCHDOG_EXPIRED)
        if not safety.interlocks or any(
            not self._valid_id(name) or closed is not True
            for name, closed in safety.interlocks
        ):
            return deny(DenyReason.INTERLOCK_OPEN)
        if safety.device_fault:
            return deny(DenyReason.DEVICE_FAULT)
        if not safety.online:
            return deny(DenyReason.OFFLINE)
        digest_body = {
            "action": command.action,
            "actor_id": command.actor_id,
            "command_id": command.command_id,
            "device_id": command.device_id,
            "tenant_id": command.tenant_id,
        }
        digest = hashlib.sha256(
            json.dumps(digest_body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.consumed_nonces.add(cap.nonce)
        self.consumed_commands[command.command_id] = digest
        return Evaluation(Decision.ALLOW_SIMULATION, "SIMULATION_ONLY", digest, "SAFE_SIMULATED_HOLD")
