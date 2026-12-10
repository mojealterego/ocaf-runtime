# Stage 0.65 OmniFin — implementation checkpoint

Date: 2026-12-10
Branch: `main`
Source basis: canonical 0.65, PDF24 semantic review and existing `src/finops_ledger.rs` plus `tests/finops_ledger.rs`.

## Existing durable Rust primitive
The repository already contains SQLite WAL/foreign-key/IMMEDIATE-transaction reservation accounting keyed by tenant and agent, checked signed-64-bit minor units, reserve/commit/release state transitions, idempotency, budget floor checks, persistence and concurrent-connection tests. Its own audit correctly warns that it is not an agent API, payment processor, provider billing reconciliation or authorization boundary.

## Added simulation integration
- Signed tenant-scoped admin capabilities are required for budget configuration and wallet revocation; capability action expansion, tenant mismatch, expiry and tampering are denied.
- Purchases require a separate FinanceApprover token bound to tenant, agent, request, exact minor-unit amount and expiry; maker-checker separation and nonce replay denial are enforced.
- Provider metering uses pinned integer rates and a reserve → commit flow, with provider/metric/rate version, source receipt digest and invoice reference.
- Per-agent quota includes reserved and committed spend; concurrent requests cannot exceed configured budget; revoked wallets deny new reservations.
- Simulated purchase reservation supports commit with receipt digest or release; it never charges a payment instrument.
- Invoice reconciliation requires exact event coverage, provider and tenant identity, unique line/event IDs and exact minor-unit amounts. Invoice receipts are idempotent.
- ROI is computed from FinanceApprover-bound value evidence and committed costs using integer minor units and Decimal rounding; formula is recorded.

## Test assets
- Added `scripts/tests/test_omnifin_sim.py`: **14 test methods authored** for capability scope, budget reduction, wallet revocation, purchase approval, maker-checker, reservation/settlement/release, metering rate/idempotency/concurrency, invoice reconciliation and ROI.
- Intended command: `python3 -m unittest scripts.tests.test_omnifin_sim -v`.
- **Execution status: PASS — 14/14 tests.** The exact `main` source and test files were fetched from GitHub, their Git blob SHA-1 values were recomputed locally, and both matched before execution. Module blob: `f02fb54e91d1a7d4c4232d0329e0a205fd5cd3db`; test blob: `ade3f6feecd889afc169b7bbe500e467507f538a`. The isolated local run completed with zero failures and zero errors. This is a local exact-source simulation test, not a hosted GitHub Actions PASS.



## Explicit non-claims
No live provider usage API, Lightning settlement, payment gateway, actual purchase, cross-host PostgreSQL failover, durable Python simulation store, external invoice signature or production identity service is connected. The Python layer is a deterministic contract simulation; the durable Rust ledger primitive remains the repository reservation implementation.

## Status

<badge>PRODUCTION_ACCEPTED_SIMULATION</badge>
The 14/14 test suite passed on exact GitHub `main` source and test blobs; both blob SHA-1 values are recorded above. The accepted scope is capability-gated budget administration, purchase reservation/receipt simulation, provider metering, tenant/provider invoice reconciliation and finance-approved ROI evidence. The Python layer is in-memory simulation; the existing Rust SQLite WAL ledger remains the durable reservation primitive. Rust `cargo test` was not run and no actual payment, purchase or provider API was invoked. `deployment_type=simulation_only`, `production_approved=false`, no external payments or purchases.
