"""Deterministic, offline cross-platform E2E engineering simulation.

This module models bounded build and UI-test orchestration. It does NOT emit
native Android/iOS/Desktop binaries or assert that real emulators ran.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import threading
from typing import Any

_COMMIT = re.compile(r"^[0-9a-f]{40,64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TARGETS = ("android", "ios", "desktop")
_MAX_STEPS = 200
_MAX_TEXT = 4096


class OmniE2EError(ValueError):
    """Invalid or unsafe engineering-simulation input."""


@dataclass(frozen=True)
class BuildRequest:
    tenant_id: str
    run_id: str
    source_commit: str
    source_digest: str
    app_id: str
    targets: tuple[str, ...]


@dataclass(frozen=True)
class ScenarioStep:
    action: str
    value: str = ""


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise OmniE2EError(f"invalid {field}")
    return value


def _digest(value: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise OmniE2EError(f"{field} must be a lowercase SHA-256 digest")
    return value


def validate_request(request: BuildRequest) -> None:
    _identifier(request.tenant_id, "tenant_id")
    _identifier(request.run_id, "run_id")
    _identifier(request.app_id, "app_id")
    if not isinstance(request.source_commit, str) or not _COMMIT.fullmatch(request.source_commit):
        raise OmniE2EError("source_commit must be a full Git object id")
    _digest(request.source_digest, "source_digest")
    if not isinstance(request.targets, tuple) or not request.targets:
        raise OmniE2EError("targets must be a non-empty tuple")
    if len(set(request.targets)) != len(request.targets):
        raise OmniE2EError("duplicate platform target")
    if set(request.targets) != set(_TARGETS):
        raise OmniE2EError("the simulation requires exactly Android, iOS and Desktop")


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OmniE2EError("value is not canonical JSON data") from exc


class OmniE2ESimulator:
    """Thread-safe, tenant-scoped and idempotent three-platform simulation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._receipts: dict[tuple[str, str, str], dict[str, Any]] = {}

    def build(self, request: BuildRequest) -> dict[str, Any]:
        validate_request(request)
        key = (request.tenant_id, request.run_id, request.source_commit)
        with self._lock:
            existing = self._receipts.get(key)
            if existing is not None:
                if existing["source_digest"] != request.source_digest or existing["app_id"] != request.app_id:
                    raise OmniE2EError("idempotency key reused with different source or app")
                return json.loads(json.dumps(existing))
            artifacts: dict[str, dict[str, str]] = {}
            for platform in sorted(request.targets):
                envelope = {
                    "schema_version": 1,
                    "artifact_kind": "SIMULATION_BUNDLE",
                    "platform": platform,
                    "tenant_id": request.tenant_id,
                    "run_id": request.run_id,
                    "source_commit": request.source_commit,
                    "source_digest": request.source_digest,
                    "app_id": request.app_id,
                    "toolchain_profile": f"{platform}-contract-v1",
                }
                raw = _canonical(envelope)
                artifacts[platform] = {
                    "artifact_kind": "SIMULATION_BUNDLE",
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": str(len(raw)),
                }
            receipt = {
                "stage_id": "0.58",
                "component": "OmniE2E",
                "status": "PASS",
                "acceptance_status": "PRODUCTION_ACCEPTED_SIMULATION",
                "tenant_id": request.tenant_id,
                "run_id": request.run_id,
                "source_commit": request.source_commit,
                "source_digest": request.source_digest,
                "app_id": request.app_id,
                "platforms": artifacts,
                "deployment_type": "simulation_only",
                "native_build_verified": False,
                "device_execution_verified": False,
                "production_approved": False,
                "external_release": "DENY",
            }
            self._receipts[key] = receipt
            return json.loads(json.dumps(receipt))


class UiScenarioSimulator:
    """Execute a tiny declarative UI state machine; no arbitrary script execution."""

    _ACTIONS = {"launch", "tap", "assert_text", "restart"}

    def run(self, scenario_id: str, steps: tuple[ScenarioStep, ...]) -> dict[str, Any]:
        _identifier(scenario_id, "scenario_id")
        if not isinstance(steps, tuple) or not 1 <= len(steps) <= _MAX_STEPS:
            raise OmniE2EError("scenario step count outside 1..200")
        state = "STOPPED"
        visible = ""
        taps = 0
        for index, step in enumerate(steps):
            if not isinstance(step, ScenarioStep) or step.action not in self._ACTIONS:
                raise OmniE2EError(f"unsupported UI action at step {index}")
            if not isinstance(step.value, str) or len(step.value) > _MAX_TEXT:
                raise OmniE2EError("UI step text exceeds limit")
            if step.action == "launch":
                state, visible = "RUNNING", "Home"
            elif step.action == "restart":
                if state != "RUNNING":
                    raise OmniE2EError("cannot restart an app that is not running")
                state, visible = "RUNNING", "Home"
            elif step.action == "tap":
                if state != "RUNNING" or not step.value.strip():
                    raise OmniE2EError("tap requires a running app and a non-empty accessible label")
                taps += 1
                visible = step.value.strip()
            elif step.action == "assert_text":
                if state != "RUNNING" or step.value != visible:
                    raise OmniE2EError(f"UI assertion failed at step {index}")
        if state != "RUNNING":
            raise OmniE2EError("scenario did not leave the application running")
        return {
            "scenario_id": scenario_id,
            "status": "PASS",
            "step_count": len(steps),
            "tap_count": taps,
            "final_visible_text": visible,
            "assertions_preserved": True,
        }


def propose_locator_repair(assertion: str, current_locator: str,
                            proposed_locator: str, approval_digest: str | None = None) -> dict[str, Any]:
    """Propose a locator change without changing the assertion itself."""
    if not all(isinstance(x, str) and x.strip() for x in (assertion, current_locator, proposed_locator)):
        raise OmniE2EError("assertion and locators must be non-empty")
    if current_locator == proposed_locator:
        raise OmniE2EError("new locator must differ from current locator")
    digest = hashlib.sha256(assertion.encode("utf-8")).hexdigest()
    approved = approval_digest == digest
    return {
        "status": "APPROVED" if approved else "AWAITING_APPROVAL",
        "original_assertion": assertion,
        "assertion_sha256": digest,
        "current_locator": current_locator,
        "proposed_locator": proposed_locator,
        "assertion_changed": False,
        "approval_required": True,
    }
