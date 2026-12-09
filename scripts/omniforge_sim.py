"""Bounded OmniForge engineering simulation: shader, fixed-step physics and asset policy."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse


class OmniForgeError(ValueError):
    """Invalid or out-of-budget Forge input."""


@dataclass(frozen=True)
class ShaderRequest:
    engine: str
    engine_version: str
    language: str
    source: str
    max_operations: int
    max_workgroup_invocations: int


@dataclass(frozen=True)
class Body:
    entity_id: str
    x_mm: int
    y_mm: int
    vx_mm_s: int
    vy_mm_s: int


@dataclass(frozen=True)
class AssetCandidate:
    asset_id: str
    source_url: str
    license_id: str
    sha256: str
    price_minor: int
    tenant_budget_minor: int
    approved_by: str | None


_ENGINES = {"bevy", "unreal"}
_LANGUAGES = {"glsl", "hlsl"}
_FORBIDDEN = re.compile(r"\b(include|for|while|do|goto|discard|asm|eval|system)\b|#\s*(include|extension)", re.I)
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:[uUfF])?|==|!=|<=|>=|\+\+|--|&&|\|\||[{}();,=+*/<>\[\].-]")


def _ident(value: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        raise OmniForgeError(f"invalid {field}")
    return value


def compile_shader_simulated(request: ShaderRequest) -> dict[str, Any]:
    """Parse a deliberately restricted shader subset; never invokes a GPU/compiler."""
    if not isinstance(request, ShaderRequest):
        raise OmniForgeError("shader request must use the typed contract")
    _ident(request.engine, "engine")
    if request.engine not in _ENGINES:
        raise OmniForgeError("unsupported engine profile")
    if not isinstance(request.engine_version, str) or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", request.engine_version):
        raise OmniForgeError("engine version must be explicitly pinned")
    if request.language not in _LANGUAGES:
        raise OmniForgeError("shader language must be GLSL or HLSL")
    if not isinstance(request.source, str):
        raise OmniForgeError("shader source must be text")
    try:
        source_bytes = request.source.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise OmniForgeError("shader source must be valid UTF-8") from exc
    if not 1 <= len(source_bytes) <= 65536:
        raise OmniForgeError("shader source size outside bounds")
    if isinstance(request.max_operations, bool) or not isinstance(request.max_operations, int) or not 1 <= request.max_operations <= 10000:
        raise OmniForgeError("operation budget outside 1..10000")
    if isinstance(request.max_workgroup_invocations, bool) or not isinstance(request.max_workgroup_invocations, int) or not 1 <= request.max_workgroup_invocations <= 1024:
        raise OmniForgeError("workgroup budget outside 1..1024")
    if _FORBIDDEN.search(request.source):
        raise OmniForgeError("shader contains a forbidden directive or unbounded operation")
    if request.source.count("{") != request.source.count("}") or request.source.count("{") > 16:
        raise OmniForgeError("unbalanced or excessive shader blocks")
    source = re.sub(r"(?m)^\s*#version\s+\d+\s*$", "", request.source)
    if re.search(r"(?m)^\\s*#", source):
        raise OmniForgeError("unsupported shader preprocessor directive")
    tokens = _TOKEN.findall(source)
    residue = _TOKEN.sub("", source)
    if residue.strip():
        raise OmniForgeError("shader contains unsupported syntax")
    if not re.search(r"\bvoid\s+main\s*\(", request.source):
        raise OmniForgeError("shader main entrypoint is required")
    if not request.source.strip().endswith("}"):
        raise OmniForgeError("shader body is incomplete")
    operations = sum(token in {"=", "+", "-", "*", "/", "++", "--"} for token in tokens)
    if operations > request.max_operations:
        raise OmniForgeError("shader operation budget exceeded")
    if request.language == "glsl":
        dimensions = {axis: 1 for axis in ("x", "y", "z")}
        for axis, raw_value in re.findall(r"local_size_([xyz])\\s*=\\s*(\\d+)", request.source):
            dimensions[axis] = int(raw_value)
        invocations = dimensions["x"] * dimensions["y"] * dimensions["z"]
        if invocations > request.max_workgroup_invocations:
            raise OmniForgeError("GLSL workgroup invocation budget exceeded")
    else:
        invocations = 1
        for axis in re.findall(r"numthreads\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", request.source):
            invocations = max(invocations, int(axis[0]) * int(axis[1]) * int(axis[2]))
        if invocations > request.max_workgroup_invocations:
            raise OmniForgeError("HLSL threadgroup invocation budget exceeded")
    ir = {"engine": request.engine, "engine_version": request.engine_version,
          "language": request.language, "tokens": tokens, "operations": operations,
          "workgroup_invocations": invocations, "ir_kind": "SIMULATED_SHADER_IR"}
    digest = hashlib.sha256(json.dumps(ir, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"status": "PASS", "artifact_kind": "SIMULATED_SHADER_IR", "sha256": digest,
            "engine": request.engine, "engine_version": request.engine_version,
            "operations": operations, "workgroup_invocations": invocations,
            "gpu_execution_verified": False, "native_compilation_verified": False}


def simulate_physics(bodies: tuple[Body, ...], ticks: int, tick_hz: int = 60) -> dict[str, Any]:
    """Deterministic integer-mm physics fixture with fixed-step integration."""
    if not isinstance(bodies, tuple) or not 1 <= len(bodies) <= 1000:
        raise OmniForgeError("body count outside 1..1000")
    if isinstance(ticks, bool) or not isinstance(ticks, int) or not 1 <= ticks <= 10000:
        raise OmniForgeError("tick count outside 1..10000")
    if isinstance(tick_hz, bool) or not isinstance(tick_hz, int) or not 1 <= tick_hz <= 240:
        raise OmniForgeError("tick rate outside 1..240 Hz")
    seen: set[str] = set()
    state: list[dict[str, Any]] = []
    for body in bodies:
        if not isinstance(body, Body):
            raise OmniForgeError("every physics entity must be a Body value")
        _ident(body.entity_id, "entity_id")
        if body.entity_id in seen:
            raise OmniForgeError("duplicate physics entity")
        seen.add(body.entity_id)
        values = (body.x_mm, body.y_mm, body.vx_mm_s, body.vy_mm_s)
        if any(isinstance(v, bool) or not isinstance(v, int) or abs(v) > 10**9 for v in values):
            raise OmniForgeError("physics values must be bounded integer millimeters")
        state.append({"id": body.entity_id, "x": body.x_mm, "y": body.y_mm,
                      "vx": body.vx_mm_s, "vy": body.vy_mm_s})
    # Fractional remainders are retained per entity to avoid float drift.
    remainders = {body["id"]: [0, 0] for body in state}
    for _ in range(ticks):
        for body in state:
            rem = remainders[body["id"]]
            dx, rem[0] = divmod(body["vx"] + rem[0], tick_hz)
            dy, rem[1] = divmod(body["vy"] + rem[1], tick_hz)
            body["x"] += dx
            body["y"] += dy
            if abs(body["x"]) > 10**12 or abs(body["y"]) > 10**12:
                raise OmniForgeError("physics world coordinate budget exceeded")
    canonical = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    return {"status": "PASS", "ticks": ticks, "tick_hz": tick_hz,
            "body_count": len(state), "state_sha256": hashlib.sha256(canonical).hexdigest(),
            "simulation_only": True, "gpu_execution_verified": False}


def validate_asset_candidate(candidate: AssetCandidate, allowed_hosts: tuple[str, ...],
                             allowed_licenses: tuple[str, ...] = ("CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0")) -> dict[str, Any]:
    """Check provenance, allowlisted origin, license, budget and human approval; no purchase."""
    if not isinstance(candidate, AssetCandidate):
        raise OmniForgeError("asset candidate must use the typed contract")
    _ident(candidate.asset_id, "asset_id")
    try:
        parsed = urlparse(candidate.source_url) if isinstance(candidate.source_url, str) else None
        port = parsed.port if parsed is not None else None
    except ValueError as exc:
        raise OmniForgeError("asset URL port is invalid") from exc
    if (parsed is None or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or port not in (None, 443) or parsed.fragment):
        raise OmniForgeError("asset source must be a credential-free HTTPS URL on the default port")
    host = parsed.hostname.lower().rstrip(".")
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise OmniForgeError("asset source must use a DNS hostname, not an IP literal")
    if not isinstance(allowed_hosts, tuple) or not all(isinstance(item, str) for item in allowed_hosts):
        raise OmniForgeError("asset host allowlist must be a tuple of hostnames")
    if not isinstance(allowed_licenses, tuple) or not all(isinstance(item, str) for item in allowed_licenses):
        raise OmniForgeError("asset license allowlist must be a tuple")
    allowed = {item.lower().rstrip(".") for item in allowed_hosts}
    if host not in allowed:
        raise OmniForgeError("asset source host is not allowlisted")
    if candidate.license_id not in allowed_licenses:
        raise OmniForgeError("asset license is absent or not allowed")
    if not isinstance(candidate.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", candidate.sha256):
        raise OmniForgeError("asset provenance SHA-256 is required")
    for value in (candidate.price_minor, candidate.tenant_budget_minor):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise OmniForgeError("asset price and budget must be non-negative minor units")
    if candidate.price_minor > candidate.tenant_budget_minor:
        raise OmniForgeError("asset exceeds tenant budget")
    if not isinstance(candidate.approved_by, str) or not candidate.approved_by.strip():
        raise OmniForgeError("explicit human approval is required before settlement")
    return {"status": "PASS", "asset_id": candidate.asset_id, "source_host": host,
            "license_id": candidate.license_id, "asset_sha256": candidate.sha256,
            "price_minor": candidate.price_minor, "approved_by": candidate.approved_by,
            "settlement_performed": False, "simulation_only": True,
            "external_purchase": "DENY"}
