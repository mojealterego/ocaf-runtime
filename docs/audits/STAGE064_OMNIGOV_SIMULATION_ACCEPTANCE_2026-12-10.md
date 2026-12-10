# Stage 0.64 OmniGov — bounded governance simulation acceptance

Date: 2026-12-10
Branch: `main`
Source basis: PDF24 semantic review (pages 15–18), PDF12–15 references and the existing Rust governance contract/journal primitives.

## Implemented
- Typed governance intents bind tenant, actor, action, resource, amount, risk and idempotency request.
- Policy allowlist and hard caps deny unknown/disabled actions, over-budget amounts, excessive risk and unauthorized manual override.
- Approval tokens bind the exact intent digest, approver identity/role, nonce, issue time and expiry; HMAC verification is simulation-only.
- Maker-checker separation, distinct roles, quorum and replay-protected approval nonces are enforced.
- Manual override requires a separately approved rule and dual control; it does not bypass hard policy denials.
- Append-only in-process audit journal records every new decision with a chained digest and HMAC; tampering is detected.
- PQC downgrade gate rejects when FIPS 203/204 capability claims, negotiated handshake and downgrade protection are unavailable. The adapter report explicitly does not cryptographically verify ML-KEM/ML-DSA; ZKP is not implemented.

## Local verification
- Offline mirror suite: **9/9 tests PASS** in an isolated local harness of the repository module.
- Existing Rust `governance_contract.rs` and `governance_journal.rs` were reviewed as adjacent repository primitives. They were not changed and Rust compile/test results are not available in this run.
- Exact GitHub HEAD blob equality, KMS/TPM signatures, PQC operation or ZKP proof are not claimed.

## Explicit non-claims
No persistent external audit service, production key custody, legal signature, actual FIPS implementation, hybrid TLS handshake, ZKP circuit/proof or external side effect is executed. HMAC is a fixture signer only.

## Verdict
`PRODUCTION_ACCEPTED_SIMULATION` for policy preflight, scoped approvals, maker-checker, replay control, manual override rules, hash-chain evidence and downgrade-denial simulation only. `deployment_type=simulation_only`, `production_approved=false`, external effects DENY.
