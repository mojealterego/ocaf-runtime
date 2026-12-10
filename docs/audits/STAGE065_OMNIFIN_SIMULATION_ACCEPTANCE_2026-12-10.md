# Stage 0.65 OmniFin — bounded FinOps acceptance

Date: 2026-12-10
Branch: `main`
Source basis: canonical 0.65, PDF24 semantic review (per-agent metering/ROI) and existing `src/finops_ledger.rs` plus `tests/finops_ledger.rs`.

## Existing durable Rust primitive
The repository already contains SQLite WAL/foreign-key/IMMEDIATE-transaction reservation accounting keyed by tenant and agent, checked signed-64-bit minor units, reserve/commit/release state transitions, idempotency, budget floor checks, persistence and concurrent-connection tests. Its own audit correctly warns that it is not an agent API, payment processor, provider billing reconciliation or authorization boundary.

## Added simulation integration
- Signed, tenant-scoped admin capabilities are required for budget configuration and wallet revocation; capability action expansion, tenant mismatch, expiry and tampering are denied.
- Purchases require a separate FinanceApprover token bound to tenant, agent, request, exact minor-unit amount and expiry; maker-checker separation and nonce replay denial are enforced.
- Provider metering uses pinned integer rates and a reserve → commit flow, with provider/metric/rate version, source receipt digest and invoice reference.
- Per-agent quota includes reserved and committed spend; concurrent requests cannot exceed the configured budget; revoked wallets deny new reservations.
- Invoice reconciliation requires exact event coverage, provider identity, unique line/event IDs and exact minor-unit amounts. Invoice receipts are idempotent.
- ROI is computed from FinanceApprover-bound value evidence and committed costs using integer minor units and Decimal rounding; formula is recorded in each report.

## Local verification
- Offline mirror suite: **15/15 tests PASS** in an isolated local harness of the new Python integration simulation.
- Existing Rust `finops_ledger.rs` and five Rust tests were reviewed but `cargo test` was not run and is not reported PASS.
- Exact GitHub HEAD blob equality, external invoice verification or any real purchase/payment is not claimed.

## Explicit non-claims
No live provider usage API, Lightning settlement, payment gateway, actual purchase, cross-host PostgreSQL failover, durable Python simulation store, external invoice signature or production identity service is connected. The Python layer is a deterministic contract simulation; the durable Rust ledger primitive remains the repository's reservation implementation.

## Verdict
`PRODUCTION_ACCEPTED_SIMULATION` for scoped administration, per-agent reservations, purchase authorization, provider metering, invoice reconciliation and ROI evidence simulation only. `deployment_type=simulation_only`, `production_approved=false`, no external payment or purchase is executed.
