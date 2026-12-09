# Stage 0.59 OmniForge — bounded engineering simulation

Date: 2026-12-09
Branch: main
Source basis: PDF21 semantic review, especially pages 20–23.

## Implemented
- Version-pinned Bevy/Unreal profiles and restricted GLSL/HLSL parser producing deterministic simulated shader IR.
- Operation and workgroup budgets; rejects includes, unsupported syntax and unbounded loop constructs.
- Integer-only fixed-step deterministic physics fixtures with bounded entity/tick counts and SHA-256 state evidence.
- 3D asset admission policy requiring HTTPS allowlisted source, declared permissive license, SHA-256 provenance, tenant budget and explicit reviewer approval.
- No shader is compiled on GPU, no Bevy/Unreal engine build is claimed, and no asset is purchased or settled.

## Tests
Command: `python3 -m unittest scripts.tests.test_omniforge_sim -v`
Coverage: pinned profiles, GLSL/HLSL parsing, operation/workgroup exhaustion, hostile directives and malformed code, deterministic physics replay, invalid entity/value bounds, host allowlist, HTTPS, license, provenance digest, quota and approval.

## Verdict
`PRODUCTION_ACCEPTED_SIMULATION` for the deterministic shader-contract, fixed-step physics and asset-admission simulation only. Actual GPU/Vulkan, Bevy/Unreal native builds, CAD interoperability, signed settlement, license enforcement at runtime and external asset purchase remain unverified and disabled. External purchase/release DENY; `production_approved=false`.
