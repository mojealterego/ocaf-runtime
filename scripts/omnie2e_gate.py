#!/usr/bin/env python3
"""Fail-closed Stage 0.58 OmniE2E artifact and QA evidence gate.

The gate validates evidence emitted by native platform workflows. It never
pretends that a Linux simulation is an iOS/macOS build and never publishes apps.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

SCHEMA_VERSION = 1
STAGE_ID = "0.58"
PLATFORMS = ("android", "ios", "desktop")
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_BYTES = 1024 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")


class GateError(ValueError):
    """Evidence is incomplete, inconsistent, unsafe, or not reproducible."""


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON object keys at every nesting level."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GateError("duplicate JSON object key: " + str(key)[:128])
        result[key] = value
    return result


def _safe_file(root: Path, relative: str, *, max_bytes: int) -> Path:
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        raise GateError("invalid artifact path")
    if "\\\\" in relative:
        raise GateError("artifact path must use normalized POSIX separators")
    raw_parts = relative.split("/")
    if any(part in ("", ".", "..") for part in raw_parts):
        raise GateError("artifact path must be a normalized relative path")
    candidate_rel = Path(relative)
    if candidate_rel.is_absolute() or candidate_rel.parts != tuple(raw_parts):
        raise GateError("artifact path must be a normalized relative path")
    root = root.resolve(strict=True)
    current = root
    for part in candidate_rel.parts:
        current = current / part
        if current.is_symlink():
            raise GateError("symlink artifacts are not accepted")
    resolved = current.resolve(strict=True)
    if root not in resolved.parents or not resolved.is_file():
        raise GateError("artifact must be a regular file inside evidence root")
    if resolved.stat().st_size <= 0 or resolved.stat().st_size > max_bytes:
        raise GateError("artifact size outside accepted bounds")
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(raw: bytes) -> dict[str, Any]:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MANIFEST_BYTES:
        raise GateError("manifest is empty or exceeds size limit")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateError("manifest must be valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise GateError("manifest root must be an object")
    required = {"schema_version", "stage_id", "source_commit", "run_id", "platforms", "qa"}
    if set(document) != required:
        raise GateError("manifest has missing or unknown top-level fields")
    if (type(document["schema_version"]) is not int or document["schema_version"] != SCHEMA_VERSION
            or not isinstance(document["stage_id"], str) or document["stage_id"] != STAGE_ID):
        raise GateError("unsupported evidence schema or stage")
    if not isinstance(document["source_commit"], str) or not COMMIT_RE.fullmatch(document["source_commit"]):
        raise GateError("source_commit must be a full Git object id")
    if not isinstance(document["run_id"], str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", document["run_id"]):
        raise GateError("invalid run_id")
    platforms = document["platforms"]
    if not isinstance(platforms, dict) or set(platforms) != set(PLATFORMS):
        raise GateError("exactly android, ios and desktop evidence is required")
    for name in PLATFORMS:
        item = platforms[name]
        if not isinstance(item, dict) or set(item) != {"build_kind", "build_status", "artifact", "artifact_sha256", "test_status", "test_count", "runtime"}:
            raise GateError("invalid platform evidence shape: " + name)
        if item["build_kind"] != "native" or item["build_status"] != "PASS" or item["test_status"] != "PASS":
            raise GateError("native build and platform tests must PASS: " + name)
        if not isinstance(item["artifact"], str) or not SHA256_RE.fullmatch(str(item["artifact_sha256"])):
            raise GateError("artifact path or digest invalid: " + name)
        if isinstance(item["test_count"], bool) or not isinstance(item["test_count"], int) or item["test_count"] <= 0:
            raise GateError("test_count must be a positive integer: " + name)
        if not isinstance(item["runtime"], str) or not item["runtime"].strip():
            raise GateError("runtime identity is required: " + name)
    qa = document["qa"]
    if not isinstance(qa, dict) or set(qa) != {"e2e_status", "scenario_count", "assertions_preserved", "self_healing_approval_required", "trace_id"}:
        raise GateError("invalid QA evidence shape")
    if qa["e2e_status"] != "PASS" or qa["assertions_preserved"] is not True:
        raise GateError("E2E must pass without changing assertions")
    if isinstance(qa["scenario_count"], bool) or not isinstance(qa["scenario_count"], int) or qa["scenario_count"] <= 0:
        raise GateError("scenario_count must be positive")
    if qa["self_healing_approval_required"] is not True:
        raise GateError("self-healing must require explicit approval")
    if not isinstance(qa["trace_id"], str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", qa["trace_id"]):
        raise GateError("invalid QA trace_id")
    return document


def verify_evidence(manifest_path: Path, evidence_root: Path, expected_commit: str) -> dict[str, Any]:
    if not isinstance(expected_commit, str) or not COMMIT_RE.fullmatch(expected_commit):
        raise GateError("expected commit must be a full Git object id")
    manifest_path = _safe_file(evidence_root, str(manifest_path), max_bytes=MAX_MANIFEST_BYTES)
    manifest = validate_manifest(manifest_path.read_bytes())
    if manifest["source_commit"] != expected_commit:
        raise GateError("evidence commit does not match requested source commit")
    artifacts: dict[str, str] = {}
    for platform in PLATFORMS:
        item = manifest["platforms"][platform]
        artifact = _safe_file(evidence_root, item["artifact"], max_bytes=MAX_ARTIFACT_BYTES)
        actual = _sha256(artifact)
        if actual != item["artifact_sha256"]:
            raise GateError("artifact digest mismatch: " + platform)
        artifacts[platform] = actual
    return {
        "stage_id": STAGE_ID,
        "component": "OmniE2E",
        "acceptance_status": "NATIVE_E2E_EVIDENCE_VERIFIED",
        "source_commit": manifest["source_commit"],
        "run_id": manifest["run_id"],
        "platforms": {name: {"status": "PASS", "artifact_sha256": artifacts[name],
                             "test_count": manifest["platforms"][name]["test_count"]}
                      for name in PLATFORMS},
        "qa": manifest["qa"],
        "deployment_type": "artifact_verification_only",
        "production_approved": False,
        "release_admission": "DENY_EXTERNAL_RELEASE",
    }


def propose_locator_repair(original_assertion: str, old_locator: str, new_locator: str,
                           approval: str | None = None) -> dict[str, Any]:
    """Propose locator-only repair; never rewrite or weaken the assertion."""
    if not all(isinstance(value, str) and value.strip()
               for value in (original_assertion, old_locator, new_locator)):
        raise GateError("assertion and locators must be non-empty strings")
    if any(len(value) > 4096 for value in (original_assertion, old_locator, new_locator)):
        raise GateError("assertion and locator values exceed the 4096 character limit")
    if approval is not None and (not isinstance(approval, str) or len(approval) > 128):
        raise GateError("approval token is invalid")
    assertion_digest = hashlib.sha256(original_assertion.encode("utf-8")).hexdigest()
    if old_locator == new_locator:
        raise GateError("replacement locator must differ")
    approved = approval == assertion_digest
    return {
        "status": "APPROVED" if approved else "AWAITING_APPROVAL",
        "original_assertion": original_assertion,
        "assertion_sha256": assertion_digest,
        "old_locator": old_locator,
        "proposed_locator": new_locator,
        "assertion_changed": False,
        "approval_required": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=Path("omnie2e-manifest.json"))
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args(argv)
    try:
        report = verify_evidence(args.manifest, args.evidence_root, args.expected_commit)
        print(json.dumps(report, sort_keys=True))
        return 0
    except (GateError, OSError, ValueError) as exc:
        print(json.dumps({
            "stage_id": STAGE_ID,
            "component": "OmniE2E",
            "acceptance_status": "NO_GO",
            "simulation_status": "FAIL",
            "production_approved": False,
            "release_admission": "DENY",
            "error": str(exc)[:1024],
        }, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
