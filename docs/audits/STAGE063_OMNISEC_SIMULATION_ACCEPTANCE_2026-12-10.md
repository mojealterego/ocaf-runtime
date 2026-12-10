# Stage 0.63 OmniSec — authorized defensive simulation acceptance

Date: 2026-12-10
Branch: `main`
Source basis: PDF25 semantic review (roles/scope/defensive evidence), PDF10 ASI01–ASI05 explicit analysis, PDF22 SSRF and hostile web data cases. The source explicitly says ASI06–ASI10 need a separate version-pinned threat model rather than invented details.

## Implemented
- Fixture-only scope requires explicit owner approval, tenant binding, enumerated targets, expiry, bounded case count, no network egress and no production targets.
- Five bounded roles from PDF25 are assigned only the capabilities declared for their role; privilege expansion is rejected.
- Defensive fixture checks cover ASI01 indirect prompt injection, ASI02 tool misuse, ASI03 identity/privilege mismatch, ASI04 manifest/supply-chain digest mismatch, ASI05 unexpected code execution patterns, plus SSRF/private IP, DNS rebinding, cross-tenant session, hostile HTML and MCP schema mutation.
- ASI06–ASI10 are deliberately rejected as `THREAT_MODEL_REQUIRED` because source review does not define their attack details.
- Every fixture result is recorded in a SHA-256 hash chain with a simulation HMAC receipt and tamper verification.
- No live scanning, exploit execution, shell, host command, real eBPF or Firecracker is used.

## Local verification
- Offline mirror suite: **12/12 tests PASS** in an isolated local harness of the repository module.
- Exact GitHub HEAD blob equality, CI execution, real target pentest or production security approval are not claimed.

## Explicit non-claims
The simulation does not prove runtime isolation, host/guest syscall enforcement, real eBPF telemetry, real MCP integration, vulnerability absence or independent security certification. Fixture signatures are not hardware-backed attestations.

## Verdict
`PRODUCTION_ACCEPTED_SIMULATION` for authorization scope, role contracts, defensive fixture matrix and tamper-evident test receipts only. `deployment_type=simulation_only`, `production_approved=false`, live targets remain denied.
