# Stage 0.58 OmniE2E — bounded simulation acceptance

Date: 2026-12-09
Branch: `main`
Decision: `PRODUCTION_ACCEPTED_SIMULATION` for the defined local simulation only.

## Implemented
- Deterministic Android, iOS and Desktop simulation bundle receipts bound to tenant, run, app ID, source commit and SHA-256 source digest.
- Thread-safe idempotency; replay with changed source/app is denied and 24 concurrent duplicate requests converge on one receipt.
- Declarative UI lifecycle state machine for launch, accessible-label tap, text assertion and restart; unknown actions and unbounded/empty scenarios fail closed.
- Locator self-healing proposes a locator-only change. The original assertion is retained and its SHA-256 digest is the explicit approval token.
- A separate native-evidence gate remains in place and accepts only actual external native artifacts, not the simulation receipts.

## Local verification
- Offline mirror harness: **25/25 tests PASS** (15 native-evidence gate tests + 10 simulation tests) for the three-platform evidence contract, artifact integrity, replay/concurrency, malformed identities/digests/targets, UI lifecycle and assertion-preserving locator approval.
- The harness was assembled from the repository implementation logic in an isolated local directory. Exact Git-blob equality to the current `main` checkout was **not established**; this is not represented as a SHA-pinned repository test run.
- Hosted workflow `ocaf-engineering-simulations.yml`, run `48416462320`, failed before exposing any job steps (`steps=null`, `logs_url=null`). No CI test result was produced.

## Unified local runner

Added `scripts/run_engineering_simulations.py`. It requires the `main` branch (or a detached Actions checkout explicitly identified as `refs/heads/main`), validates the expected Git SHA, rejects tracked and untracked working-tree changes, checks required source files, requires non-empty test results from all three stage suites and writes a JSON report. It reports native builds/live services/production approval as false.

The runner was exercised in an isolated Git mirror of repository logic: **51/51 tests PASS** (0.58: 27, 0.59: 10, 0.60: 14). The mirror had a clean `main` branch and a pinned fixture HEAD. This does **not** establish byte-for-byte equality with GitHub `main` and is not reported as an exact-HEAD repository test run.

## Explicit non-claims
No native APK/Gradle/emulator execution, iOS Xcode/SwiftUI build or simulator, native Desktop build, Playwright/Appium/device-farm run, Rust FFI compile, native signing or external release is claimed. The strict native evidence gate remains required for those claims.

## Verdict
`PASS` for the bounded deterministic engineering simulation only. Stage status: `PRODUCTION_ACCEPTED_SIMULATION`. Native build/device execution remains unverified. `deployment_type=simulation_only`, `production_approved=false`, external release `DENY`.
