# Stage 0.66 OmniPhys — deterministic safety simulation checkpoint

Date: 2026-12-10
Branch: `main`
Source basis: canonical ROADMAP.md stage 0.66; PDF24 semantic review, pages 15–18 and PDF24-004; existing child-ai-robotics-agent package.

## Source reconciliation

- Canonical 0.66 is OmniPhys: robotics and physical-action connector swarm; acceptance explicitly requires simulation-first behavior, emergency stop and separate physical permissions.
- PDF24-004 maps its hardware interlock/watchdog/offline-safe-state requirement to canonical 0.39. It is not renumbered or duplicated here.
- Existing `Agenci OCAF/packages/child-ai-robotics-agent` is a DRAFT candidate: `active_admission=DENY`, OM Engine/OMAs/OMAt not connected, native build and model execution unverified. Its existing tests are not counted as executed evidence for this checkpoint.

## Implemented increment

Added `scripts/omni_phys_sim.py`, an isolated deterministic reference model, and `src/omni_phys.rs`, a native Rust fail-closed authorization contract exported from `src/lib.rs`:
- tenant-, actor- and device-bound HMAC simulation capabilities with exact action allowlists and maximum 30-second lifetime;
- authenticated device identity gate and strict tenant/device binding;
- Python simulation replay protection for capability nonce and command ID, serialized under a process-local lock; the native Rust gate has an in-memory default plus an optional durable SQLite replay ledger (`with_replay_db`), documented in the 2026-12-11 increment below;
- emergency-stop latch, watchdog heartbeat timeout, closed-interlock checks, device fault and offline fail-closed gates;
- canonical command digest and explicit `SIMULATION_ONLY` / `SAFE_SIMULATED_HOLD` result;
- no hardware access, Zenoh publication, process launch, motor actuation or external side effect.

Added `scripts/tests/test_omni_phys_sim.py`: 22 deterministic tests covering allowed simulation path, identity/tenant/device mismatch, permission scope, expiry, capability tampering, nonce and command replay, concurrency, e-stop, watchdog, interlocks, offline, device fault, stale command timestamps and invalid clock/lifetime.

## Local test evidence

Command: `python3 -m unittest scripts.tests.test_omni_phys_sim -v`

The current source contains 22 deterministic test methods. A prior conversation reported **16/16 PASS** on a local Python runner, but this session has not independently reproduced that execution against the exact current blob. This session has not independently reproduced that execution against the exact committed blobs; treat it as a prior-session report, not fresh verified evidence.

The committed GitHub blob IDs are:
- `scripts/omni_phys_sim.py`: `d4ce6d78b723214403b0ca4f80959b09412663e8`
- `scripts/tests/test_omni_phys_sim.py`: `a9177a6eed4fd7c6499c0e29aad265d3caeb8e77`

The exact committed module and test blobs have been re-fetched and inspected. A byte-for-byte local re-execution and a green hosted Actions run are still pending. This is not a GitHub Actions PASS.

Native Rust contract originally included four unit tests for simulation-only admission, replay, e-stop, interlocks, tenant/device identity, authentication, capability tampering and watchdog expiry. Three durable-SQLite regression tests were subsequently added (seven native Rust test functions in current source); none has been confirmed by a successful Cargo run.

## CI status

The GitHub Actions runs triggered by the documentation and implementation commits are completing with `failure` in the workflow API. The associated job endpoint currently returns no step records and the job-log endpoint returns `BlobNotFound`; therefore no failing command can be attributed to this change, and no hosted Rust/Python CI PASS is claimed. Rust toolchain execution is not available through the connected GitHub runner evidence in this session.

## Explicit non-claims and remaining work

- HMAC key is a deterministic test fixture, not device PKI, secure element or production identity.
- The Python simulation and the Rust `OmniPhysGate::new` constructor use process-local/in-memory replay state. The Rust `with_replay_db` constructor adds a durable SQLite option; independent-process crash/restart, shared-host locking under real processes and cross-host/cluster fencing remain unverified and are not claimed.
- Watchdog and interlock inputs are supplied test snapshots, not hardware-sourced signals.
- No real e-stop circuit, PLC/safety controller, authenticated Zenoh device session, robot/IoT adapter, hardware-in-loop test, physical risk assessment or deployment is implemented.
- Existing child robotics agent remains DRAFT/DENY and must be integrated only through separate OMAs identity, OMAt tool authorization and OM Engine admission gates.
- Rust compilation and physical-device acceptance are not claimed.

## Status

`IMPLEMENTED` for the isolated safety decision contract only; historical local test reports are not a fresh verification of the current commit. Stage 0.66 remains `ACTIVE_TECHNICAL_OPEN` pending byte-for-byte test execution against current blobs, successful Cargo execution of the seven Rust test functions, independent-process durable replay/restart tests, Zenoh adapter integration, device-originated authenticated signals and hardware-in-loop evidence. `deployment_type=simulation_only`, `production_approved=false`.

## 2026-12-11 — durable replay-store implementation increment (EXECUTION_PENDING)

- `src/omni_phys.rs` now exposes `OmniPhysGate::with_replay_db(signing_key, path)` in addition to the isolated in-memory constructor used by deterministic tests.
- Durable mode opens a SQLite file, enables WAL and FULL synchronous commits, configures a bounded busy timeout, and creates a unique replay-key ledger. Admission of nonce and command identifiers occurs under `BEGIN IMMEDIATE`; both keys are committed atomically or neither is.
- A ledger capacity trigger fails closed at one million retained keys. Storage/lock/transaction errors map to `ReplayStoreUnavailable`; detected reuse maps to `Replay`.
- Added native Rust test functions for reuse across two independent gate instances sharing a file, concurrent admission from two gate instances/connections, and unavailable-store denial. Native test source inventory is now 7 test functions.
- Implementation commit: `12f0b05b804846d6b3debf19ec56740768ba5979`; subsequent key-time bounds and test ownership correction: `9a66b9222a8f8bd395e74ccb8638072835dda466`; current `src/omni_phys.rs` blob SHA: `b0d6a2845ac89caff497a68473267a341573f7d6`.
- The concurrent regression uses two independent SQLite connections in one process. It is not yet a separate-process test. Cross-process crash/restart recovery and filesystem fault injection remain open.
- Durable replay tests, Rust compilation, Python exact-blob tests and native CI have not been independently executed in this session. No PASS is claimed. HIL, device-originated authenticated signals, e-stop hardware, Zenoh adapter and production deployment remain unimplemented.
- The API returns only `AllowSimulation`; it does not publish Zenoh commands, create processes or actuate hardware. `production_approved=false`.
## 2026-12-11 — separate-process replay persistence regression authored (EXECUTION_PENDING)

- Added `durable_replay_store_survives_separate_process_restart`: the parent test process admits one simulation command to a file-backed SQLite ledger, drops its gate/connection, then launches the current Rust test executable as a separate process. The child process reopens the same database with the same test key, nonce and command ID and asserts `Deny(Replay)`.
- This is distinct from the existing two-connection/two-thread test: the new source test crosses a process boundary and checks replay state after the first connection is dropped.
- Native Rust test inventory is now **8 test functions**; the Python simulation module contains **16 test methods**.
- Current `src/omni_phys.rs` blob SHA: `2124132dbdf7cd15d98aed3e9d4401b9f48b00ed`.
- The test is authored but has not been run with Cargo in this session. It does not prove process restart or filesystem durability until the test process succeeds. Cross-host consensus/fencing, real device identity, Zenoh adapter and HIL remain open; `production_approved=false`.
## 2026-12-11 — simulation-only transport adapter seam (IMPLEMENTED_SOURCE / EXECUTION_PENDING)

- Added the Rust `OmniPhysAdmission` seam implemented by `OmniPhysGate` and `OmniPhysTransportAdapter` with a narrowly scoped `OmniPhysSimulationPublisher` contract.
- The adapter publishes only to the fixed key expression `ocaf/simulation/omni-phys/command`; payload format is versioned and contains only `mode=SIMULATION_ONLY` plus a validated lowercase SHA-256 command digest. It does not contain actuator name, raw command payload, or physical action parameters.
- `DENY` does not invoke the publisher. Malformed admission digests fail closed. Publisher errors are propagated as adapter errors; they are not reported as successful dispatch.
- Four native Rust unit tests were added for denial/no publication, fixed simulation envelope, malformed digest rejection and transport failure propagation. Current native Rust test function inventory: **12**.
- This is a transport-neutral simulation publisher interface, not a live Zenoh session binding. The actual Zenoh `Session` adapter, real device-authenticated telemetry, safety PLC/interlock signals, physical actuator path and HIL remain open. No live hardware side effects are implemented or authorized.
- Exact test execution against the current Rust blobs remains pending; no Cargo PASS is claimed.
## 2026-12-11 — native Zenoh simulation publisher and replay namespace hardening (SOURCE_IMPLEMENTED / EXECUTION_PENDING)

- Replay keys are now SHA-256 namespaced by domain version, tenant and device, separately for capability nonce and command ID. The admission transaction also checks the previous unscoped key form before inserting the new hashed keys, so legacy replay records continue to deny a duplicate during migration.
- Added native `ZenohOmniPhysSimulationAdapter` in `src/transport/mod.rs`. It uses the existing `ZenohTransport::session()` and asynchronous `Session::put(...).await` path, but only accepts the fixed `ocaf/simulation/omni-phys/command` key expression and the validated `SIMULATION_ONLY` envelope. It has no caller-supplied topic or physical-actuation method.
- Extracted `omni_phys_simulation_envelope` as a common digest/payload validator used by both the transport-neutral test adapter and native Zenoh adapter. DENY maps to no envelope; invalid digest fails closed.
- Added native Rust regressions for tenant/device replay-key scope, legacy unscoped replay migration, and end-to-end gate-to-simulation-adapter dispatch/replay. Combined with the four adapter policy tests, native Rust source inventory is now **15 `#[test]` functions**.
- The Zenoh adapter is source-implemented under the existing `zenoh` feature; **feature-enabled Cargo compilation and runtime publication have not been executed in this session**. No live hardware, device-originated authentication, physical actuator path, PLC/interlock source or HIL is present.
- Current stage remains `ACTIVE_TECHNICAL_OPEN`, `deployment_type=simulation_only`, `production_approved=false`. A source test count is not a Cargo PASS.

## 2026-12-12 — Zenoh adapter compile-boundary correction (SOURCE_FIXED / EXECUTION_PENDING)

- Static source review found that `ZenohOmniPhysSimulationAdapter::dispatch` calls `.context(...)` on the Zenoh publish future while `src/transport/mod.rs` did not import the `anyhow::Context` extension trait. This would prevent method resolution in Rust compilation when the feature-gated adapter is compiled.
- Added the explicit `use anyhow::Context;` import. No runtime behavior, authorization policy, topic, payload or hardware capability changed.
- Fix commit on `main`: `70e568babffefd15b805e0e3c1aaf16e103e1381`; updated `src/transport/mod.rs` blob: `253fb7deefe5d84256919abc4ee62b92ed3cf6da`.
- This is a source-level correction, **not** a Cargo compile PASS. Required next verification: `cargo check --features zenoh`, focused `cargo test --features zenoh` and Python exact-blob tests. No execution result is claimed here.
- Stage 0.66 remains `ACTIVE_TECHNICAL_OPEN`; `production_approved=false`.


## 2026-12-12 — compile-boundary and focused CI follow-up (SOURCE_COMMITTED / EXECUTION_PENDING)

- The native Zenoh adapter's `.context(...)` call is now supported by an explicit `use anyhow::Context;` import in `src/transport/mod.rs`. This was a source correction only; no compile success is inferred.
- The Rust CI workflow now has focused gates for the 16 OmniPhys Python tests, stage 0.67–0.70 Python regression classes, Zenoh-feature library compilation and the 15 native OmniPhys Rust test functions.
- Current native source inventory: 22 Python test methods, 20 Rust `#[test]` functions and 1 Rust TCP/Zenoh integration test. The Zenoh adapter only publishes the fixed simulation topic and has no physical actuator method; actual session publication, device-originated authenticated signals, safety PLC inputs and HIL remain unverified.
- GitHub Actions for the latest source commit returned immediate failure with `runner_id=0`, no step records and unavailable job logs. This does not establish a test failure or a PASS. The local execution environment has no Cargo/Rust toolchain.
- Stage remains `ACTIVE_TECHNICAL_OPEN`, `deployment_type=simulation_only`, `production_approved=false`.


## 2026-12-12 — local two-session Zenoh integration regression (SOURCE_COMMITTED / EXECUTION_PENDING)

- Added `tests/omni_phys_zenoh_sim.rs`, compiled only with the `zenoh` feature. The test opens a peer session and a client session over a loopback TCP endpoint and subscribes only to the fixed `ocaf/simulation/omni-phys/command` expression.
- The test covers five outcomes: unauthenticated identity, latched E-STOP and open interlock each return DENY without publication; an authorized simulation request emits exactly the versioned `SIMULATION_ONLY` envelope containing only the command digest; replay is denied and emits no second message.
- The assertion explicitly rejects actuator/action and device identifiers in the published payload. This is a local transport integration fixture, not device-originated identity, safety PLC, cross-host fencing or HIL.
- Test source blob: `05ae03c9a94e303c05949ac995a7a07479bd5835`. Added Cargo CI command: `cargo test --locked --features zenoh --test omni_phys_zenoh_sim -- --test-threads=1`; workflow blob: `edfd4c18c395088bab8da624a8a63861b09f5a98`.
- Current authored inventory: 22 Python unit methods, 20 Rust unit-test functions and 1 Rust TCP/Zenoh integration test. None of the added source tests is claimed as executed PASS.
- All available GitHub Actions attempts in this session terminate before exposing a runner/step list (`runner_id=0`, `steps=[]`); job logs are unavailable. No Cargo compile, Zenoh integration or Python exact-blob PASS is claimed.
- Stage 0.66 remains `ACTIVE_TECHNICAL_OPEN`, `deployment_type=simulation_only`, `production_approved=false`.

- Additional safety regression coverage (test blob `05ae03c9a94e303c05949ac995a7a07479bd5835`): E-STOP latch and open-interlock denials are asserted at the real loopback Zenoh adapter boundary, with an explicit no-message check after each denial. This remains an authored integration test, not executed PASS.


## 2026-12-23 — focused simulation gate ordering (SOURCE_COMMITTED / EXECUTION_PENDING)

- The focused Python tests for 0.66–0.70 now execute immediately after checkout and **before** the pinned Tree-sitter package installation. These simulator suites use only Python standard-library modules and should not be blocked by optional semantic-analysis dependencies.
- Current `.github/workflows/rust.yml` blob: `edfd4c18c395088bab8da624a8a63861b09f5a98`.
- The Rust CI run for current head `bac4aab91253ccacff506307b7789db7aa23a057` still failed before allocating a runner (`runner_id=0`, no step records). Thus the reordered gate is configured but not executed; no test result is claimed.


## 2026-12-23 — signed device identity proof and key separation (SOURCE_COMMITTED / EXECUTION_PENDING)

- **Rust DeviceIdentity** now carries a lowercase SHA-256 `credential_digest` and an HMAC-SHA256 `identity_proof` over the versioned canonical tuple `ocaf-omni-phys-device-identity-v1\n{tenant_id}\n{device_id}\n{credential_digest}`.
- **Key separation:** `OmniPhysGate` now requires two independent secrets: server-only `signing_key` for capability issuance/verification and `identity_verification_key` for proofs emitted by the trusted device-identity authority. Constructors reject keys shorter than 32 bytes and reject identical keys. The identity authority does not receive the capability signing key.
- The Rust gate verifies the identity proof after tenant/device binding and before capability/safety admission. Missing, tampered, malformed-digest or transplanted identity proofs fail closed as `DeviceUnauthenticated`; tenant/device mismatch remains a separate denial.
- The Python simulator uses the same canonical payload and independent private keys; `issue_device_identity` is a fixture convenience for trusted-issuer simulation. It rejects identical or undersized keys.
- Added Rust regressions for missing/tampered proof, proof transplant to another device, altered/malformed credential digest, identity-key/capability-key separation and rejection of key reuse. Added Python regressions for proof tampering/transplant, digest validation, identity proof not reusable as a capability signature and same-key configuration denial.
- Current 0.66 source inventory: **21 Python test methods, 19 Rust unit-test functions and 1 Rust TCP/Zenoh integration test**. Test sources are authored only; no Python/Cargo/Zenoh runtime PASS is claimed.
- Current source pins: `src/omni_phys.rs` `475982524418f642e51e8761ceb93d389ee2a28b`; `scripts/omni_phys_sim.py` `053596c39a9cb4ad038522024121421ec75f8fe6`; `scripts/tests/test_omni_phys_sim.py` `ca96e6941cf8e5109247b437be8a6e5a1df496d0`; `tests/omni_phys_zenoh_sim.rs` `acfc1a1c5459c17c9937d9f8924e5067bd2ee292`.
- **Operational boundary:** HMAC identity proofs are a simulation contract. A production deployment must provision and protect the distinct identity-authority key, rotate it independently, and ensure the key is never delivered to an untrusted device. Certificate/secure-element attestation, device-originated live telemetry, cross-host replay consensus and HIL remain open.
- Stage 0.66 remains `ACTIVE_TECHNICAL_OPEN`, `deployment_type=simulation_only`, `production_approved=false`.


## 2026-12-23 — proof payload API and current source pin correction

- `DeviceIdentity::proof_payload()` now exposes the versioned canonical byte sequence to the trusted identity authority without exposing either secret key. The authority computes HMAC-SHA256 with the identity-verification key; the gate checks it before authorizing a command.
- Current native source blob: `src/omni_phys.rs` `3cb295143fab215d41497f0961fa4ce87ba5b9c1`; Zenoh integration blob: `tests/omni_phys_zenoh_sim.rs` `acfc1a1c5459c17c9937d9f8924e5067bd2ee292`; Python simulator blob: `scripts/omni_phys_sim.py` `053596c39a9cb4ad038522024121421ec75f8fe6`; Python tests blob: `scripts/tests/test_omni_phys_sim.py` `8ce8eaccd52b5110779d8993b91a5593a93f4fe4`.
- Key role: the device-identity authority is the HMAC issuer; an untrusted device is not given the identity-verification key. The capability signing key remains a separate server-only secret. A production deployment still needs managed provisioning, rotation, revocation and secure storage for both authorities.
- Current authored 0.66 inventory remains 21 Python test methods, 19 Rust unit tests and 1 Rust TCP/Zenoh integration test. Execution has not been verified; no PASS or production approval is claimed.


## 2026-12-23 — identity authority key isolation regression (SOURCE_COMMITTED / EXECUTION_PENDING)

- Added negative tests in Rust and Python proving that an otherwise well-formed identity proof signed under a different identity-authority key is denied.
- Current 0.66 inventory: **22 Python test methods, 20 Rust unit-test functions and 1 Rust TCP/Zenoh integration test**.
- Updated source pins: `src/omni_phys.rs` `475982524418f642e51e8761ceb93d389ee2a28b`; `scripts/tests/test_omni_phys_sim.py` `ca96e6941cf8e5109247b437be8a6e5a1df496d0`.
- Tests remain authored and not executed; no PASS or production approval is claimed.


## 2026-12-23 — HMAC identity-proof trust boundary clarification

- The distinct `identity_verification_key` is still an HMAC shared secret held by both the trusted identity issuer and the verifying runtime. **This provides domain separation from the capability-signing key, but it does not create a non-forgeable issuer/runtime boundary:** any process holding the HMAC verification key can also mint a valid identity proof.
- This is acceptable only for the current deterministic engineering simulation contract. It must not be described as hardware attestation, device PKI, or an identity authority that is cryptographically unable to be impersonated by the gate.
- Production acceptance requires replacing the HMAC proof verifier with an asymmetric verify-only public-key contract (e.g. Ed25519 or an X.509/secure-element-backed certificate chain), with the private signing key held only by the identity authority/device and with rotation, revocation and key provenance policy.
- Until that verifier replacement and real device-originated evidence exist, `DeviceIdentity` proof remains simulation-only and `production_approved=false`.
