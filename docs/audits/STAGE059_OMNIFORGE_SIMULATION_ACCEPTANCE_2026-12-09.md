# Stage 0.59 OmniForge — bounded engineering simulation acceptance

Date: 2026-12-09
Branch: `main`
Source basis: PDF21 semantic review, especially pages 20–23.
Decision: `PRODUCTION_ACCEPTED_SIMULATION` for the bounded deterministic simulator only.

## Implemented
- Pinned Bevy/Unreal profile labels and restricted GLSL/HLSL source parser that emits deterministic `SIMULATED_SHADER_IR`, never an executable shader.
- Bounded operation/workgroup accounting; preprocessor includes, dynamic `for`/`while` loops, unsupported directives, malformed syntax and over-budget workgroups are rejected.
- Integer-only fixed-step physics fixtures with bounded entities/ticks and SHA-256 state receipts.
- Asset admission validates exact HTTPS host allowlist, no credentials/non-default port/fragment, SHA-256 provenance, allowed license metadata, tenant price budget and named reviewer approval.
- Purchase/settlement is not performed; external purchase is always denied.

## Local verification
- Offline mirror harness: **10/10 tests PASS** across GLSL/HLSL fixtures, pinned engine-profile fields, operation/workgroup and loop rejection, deterministic physics replay, invalid entities/values, asset host/URL/license/provenance/budget/approval denials.
- The harness was assembled from the repository implementation logic in an isolated local directory. Exact Git-blob equality to the current `main` checkout was **not established**; this is not represented as a SHA-pinned repository test run.
- Hosted workflow `ocaf-engineering-simulations.yml`, run `48416462320`, failed before exposing any job steps (`steps=null`, `logs_url=null`). No CI test result was produced.

## Explicit non-claims
No native Bevy/Unreal compile, real GLSL/HLSL compiler, SPIR-V validation, Vulkan/GPU execution, physical/CAD integration, L402 settlement, purchase or external licensing verification is claimed. Simulated IR is not a GPU artifact.

## Verdict
`PASS` for the restricted shader-contract, fixed-step physics and asset-admission simulation only. Stage status: `PRODUCTION_ACCEPTED_SIMULATION`. `deployment_type=simulation_only`, `production_approved=false`, external purchase/release `DENY`.
