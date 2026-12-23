# OCAF stages 0.67–0.77 — engineering simulation batch

Branch: \`main\`
Source basis: canonical \`ROADMAP.md\`; \`PDF11\`–\`PDF17\` semantic reviews; \`PDF23\`, \`PDF24\`, \`PDF25_26\` semantic reviews. Source reviews are requirements maps, not proof of implementation.

## Implemented batch

| Stage | Domain | Implemented contract |
|---|---|---|
| 0.67 | OmniCog + OmniGraph | SQLite WAL bitemporal memory, four memory layers, tenant-scoped as-of query, source digest/trust gate, deletion, acyclic tenant-scoped knowledge DAG edges, deterministic non-authoritative merge proposals |
| 0.68 | OmniSleep + OmniPrune | deterministic retention/quality decay, bounded catch-up scheduler, consolidation plan and snapshot rollback/finalize |
| 0.69 | OmniArbitrage | SLA/cost/latency/quality routing, deterministic epsilon exploration, BATNA fallback, outage fail-closed |
| 0.70 | OmniContract + OmniChaos | typed retry contract, idempotency guard, bounded retries, circuit breaker, half-open single probe and bounded in-flight/queue load shedding |
| 0.71 | OmniStrategy | bounded DAG/topological planning, cycle/missing dependency detection, cost cap, independent outcome verifier callback, retry/backoff error memory and counterfactual gate |
| 0.72 | OmniSense + OmniEvolve | bounded UCB-style graph exploration, shadow-only candidate registry, base-digest binding, explicit human promotion gate |
| 0.73 | OmniVerify + OmniHomeostasis | exhaustive finite-state invariant checker with explicit state cap, resource budget reservation/release |
| 0.74 | OmniCausal | validated acyclic structural causal model, deterministic interventions/counterfactuals, HMAC-authenticated one-use candidate-digest-bound deployment approval |
| 0.75 | OmniLatent + OmniAdaptive | model/version/dimension-bound embeddings, lease epochs and expiry, allowlisted callable sandbox (no eval/exec) |
| 0.76 | OmniMath | independently checked bounded equality proof graph; Lean receipt accepted only with explicit kernel verification input |
| 0.77 | OmniInference + OmniTDA | normalized posterior, expected-free-energy selection, repeatable beta-0 connectivity and falsifiable metric comparison |

## Evidence

- Implementation: \`scripts/omni_ecosystem_sim.py\`
- Tests: \`scripts/tests/test_omni_ecosystem_sim.py\`
- Test command: \`python3 -m unittest scripts.tests.test_omni_ecosystem_sim -v\`
- Current source inventory (2026-12-12): 110 stage test methods across 0.67–0.77 plus 2 shared numeric-validation tests. Counts: 0.67=17, 0.68=17, 0.69=5, 0.70=13, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3. This replaces earlier historical counts below; it is authored-source coverage, not execution evidence.

## Source pinning and execution status

- `scripts/omni_ecosystem_sim.py` blob SHA: `a9414c2c5c1d49adf9f98a211ce7ac99cc706c40`.
- `scripts/tests/test_omni_ecosystem_sim.py` blob SHA: `623c1c4fc589be2a8b75e71934d7fc48c12cb508`.
- `src/omni_phys.rs` blob SHA: `4e2c2a8eddef5865da52325030abf1f182ccf2f8`.
- `src/lib.rs` blob SHA: `cb37e6785aae17b39bfc7d5a93bb88300a69a8ac`.
- `formal/OmniMath.lean` blob SHA: `e2d60d9530121dbc6ccbe7030c6662fe219e666a`.

The 28 Python test cases are committed but have not been independently executed against these exact re-fetched blobs in this session. GitHub Actions for the current main head report immediate `failure`; the workflow-job endpoint returns no step records and the job-log endpoint returns `BlobNotFound`. No test PASS or Rust compilation PASS is claimed from those runs.

## Explicit limitations

- 0.67 CRDT merge is a deterministic proposal merge only; it is not authoritative consensus or fencing. SQLite deletion currently marks all stored versions deleted; no external legal-erasure workflow is integrated.
- 0.68 scheduler is an explicit deterministic plan API, not a daemon or wall-clock scheduler.
- 0.69 epsilon exploration uses a deterministic seed fixture, not a statistically validated online bandit.
- 0.70 circuit breaker is in-process; no distributed breaker state is claimed. The timeout is a typed policy bound, not an OS-enforced cancellation mechanism in this fixture.
- 0.71 independent verifier is injected; the model does not execute external side effects.
- 0.72 promotion is a domain gate; it does not write code, merge branches or alter \`main\`.
- 0.73 finite enumeration is bounded model checking, not an SMT solver or universal proof.
- 0.74 causal equations are caller-supplied deterministic functions; no causal identification from observational data is claimed. Deployment approval is HMAC-authenticated and one-use in memory; key management, durable immutable audit storage and independent human identity verification are not integrated.
- 0.75 leases are process-local; sandbox dispatches registered functions and does not isolate native processes.
- 0.76 is not a Lean 4 kernel, Z3 or cvc5 execution. No theorem is claimed certified by those tools.
- 0.77 beta-0 is a thresholded connectivity diagnostic, not full persistent homology or validated active inference on a production model.

No hosted CI result is inferred. No hardware, production service, external provider, Lean/Z3/cvc5 binary or model backend is claimed as executed. All stage release/production approvals remain false until their native integration and separate acceptance gates are satisfied.


## 2026-12-11 — 0.68 validation hardening increment (EXECUTION_PENDING)

- Hardened `MemoryConsolidator` construction: reject non-record values, duplicate cache keys, malformed SHA-256 digests, non-finite/out-of-range quality and invalid/bool timestamps or TTLs before building the cache map.
- Hardened consolidation planning: require an exact positive integer clock and a finite numeric quality threshold in [0,1].
- Hardened scheduler completion: reject bool, non-integer, zero, negative and null timestamps before set membership or state mutation.
- Added three focused regression tests: duplicate/invalid cache admission, non-finite thresholds and invalid clocks, invalid scheduler completion timestamps.
- Implementation commit: `30a70fc3452dd4a730b0d8cd8affdc8a71a9268f`; test commit: `6da143bf6617d3120ab29a7b35288c019e6bb67e`.
- The 31 test methods in `scripts/tests/test_omni_ecosystem_sim.py` are authored; **execution against the new main SHA is not verified** because the available GitHub Actions run has no job steps/log blob and this session's container cannot resolve github.com for a local clone. No PASS is claimed.
- 0.68 remains `ACTIVE_TECHNICAL_OPEN`; no daemon, distributed scheduler, deployment or production approval is claimed.


## 2026-12-11 — 0.70 and 0.75 concurrency/input hardening (EXECUTION_PENDING)

- **0.70:** `CircuitBreaker` now serializes state transitions with a lock, admits only one half-open probe, validates exact integer clocks and boolean outcomes, and rejects probe results without a corresponding admission or results while OPEN.
- **0.70 tests:** added concurrent single-probe admission and invalid-clock/result/unadmitted-probe regressions.
- **0.75:** `LeaseWorkQueue` now rejects bool/non-integer clocks and TTLs, validates completion token shape, and preserves epoch fencing when the same worker reclaims a task.
- **0.75 tests:** added invalid clock/TTL/completion and same-worker stale-epoch regressions.
- Implementation commits: `ff63ca135d5dc5f124ffd3ddf8d7c8e786822496`, `e82ccea1671cb4ab454b26588d55ff8d4e4dc745`; test commits: `d9b961b6610acdd6d2c0afdc4563da29781c7960`, `1375967e80f084b10bfa142efff81c294cfc6d2b`.
- The 35 test methods covering 0.67–0.77 are authored. Execution against the exact current main blobs remains pending; GitHub Actions currently returns failed runs with no step records/log blob, and this session cannot clone GitHub due unavailable DNS. **No PASS is claimed.**
- 0.70 and 0.75 remain `ACTIVE_TECHNICAL_OPEN`; process-local state is not distributed resilience or production execution.

## 2026-12-11 — second hardening pass across 0.67–0.77 (EXECUTION_PENDING)

- 0.67 OmniCog/OmniGraph: memory writes are idempotent for an identical tenant/memory/transaction identity and reject conflicting reuse. Memory and graph deletions now use transaction-time tombstones, preserving pre-deletion as-of reads; graph cycle checks ignore edges created after the candidate transaction time. Four additional temporal/idempotency regressions.
- 0.69 OmniArbitrage: provider offers and routing policy values are validated at admission; duplicate/invalid provider IDs, non-finite metrics, boolean numeric values and malformed health flags fail closed. Two regressions.
- 0.71 OmniStrategy: replaced recursive DFS with deterministic heap-based Kahn topological planning, avoiding Python recursion exhaustion on deep DAGs; budgets, dependencies and outcome data are validated, verifier exceptions and unsuccessful outcomes fail closed. Four additional regressions.
- 0.72 OmniEvolve: exact boolean gates are required for shadow-only and regression-free candidate admission.
- 0.73 OmniVerify/Homeostasis: invariant predicates receive read-only state, must return exact booleans, and resource ledgers are revalidated before mutation. Three additional regressions.
- 0.74 OmniCausal: structural model schemas are checked, equation exceptions fail closed, and one-use HMAC approval consumption is synchronized. Two additional regressions including concurrent single-use consumption.
- 0.75 OmniAdaptive: work leases are immutable and completion is one-use with epoch fencing; allowlisted callable arguments are bounded JSON data only (depth, count, value and byte caps), never evaluated source code. Three additional regressions.
- 0.76 OmniMath: equality proof graph has explicit node/step/expression caps; receipt flags require exact booleans. One additional regression.
- 0.77 OmniInference/TDA: hypothesis values are strict finite numerics, point clouds and dimensions are bounded, and falsifiable metrics reject booleans. One additional regression.
- Current Python regression inventory: 53 test methods across 0.67–0.77. Source-level native OmniPhys inventory: 7 Rust #[test] cases. These are authored tests, not executed results.
- Implementations are committed on main; exact current Python/Rust execution remains unverified. A GitHub Actions run at the current repository head reports failure, while the connected workflow-job endpoint supplies no step entries and the job-log endpoint returns BlobNotFound. A direct local clone cannot resolve github.com in the current container. No PASS is claimed.
- Stages 0.67–0.77 remain ACTIVE_TECHNICAL_OPEN. No external model provider, hardware, Lean kernel, Z3/cvc5 solver or production executor has been run.

## 2026-12-11 — current reconciled implementation inventory (EXECUTION_PENDING)

- 0.67: identifier grammar now accepts underscore identifiers used by tenant/worker IDs; invalid UTF-8 memory strings are rejected as StageError; merge events require a lowercase SHA-256 digest. Current count: 9 Python test methods.
- 0.68: consolidation plans are bound to a canonical digest of the complete cache snapshot and recomputed at commit; stale snapshots and modified keep/prune plans are rejected. Current count: 8 Python test methods.
- 0.70: retry policy requires exact integer/boolean fields; adapter results must be exact booleans; unexpected adapter exceptions terminate with a fail-closed error result. Current count: 7 Python test methods.
- 0.72: bounded graph search validates expansion limits, hypothesis records and exact visit counters; candidate promotion is serialized to prevent concurrent double promotion. Current count: 6 Python test methods.
- 0.73: resource budget reserve/release operations are serialized; concurrent reservations cannot exceed configured limits. Current count: 6 Python test methods.
- 0.74: structural causal model validation now uses bounded iterative topological ordering (maximum 4096 nodes), avoiding recursion exhaustion on deep DAGs. Current count: 5 Python test methods.
- 0.76: proof step validation rejects non-string rule values before set membership. Current count: 4 Python test methods.
- Reconciled Python test inventory by stage: 0.67=9, 0.68=8, 0.69=4, 0.70=7, 0.71=6, 0.72=6, 0.73=6, 0.74=5, 0.75=5, 0.76=4, 0.77=3. Total: **63 authored test methods**.
- OmniPhys 0.66 contains **7 authored Rust test functions**. The durable SQLite replay implementation is committed, but the concurrency tests use two independent connections in one process; no separate-process crash/restart test has been executed.
- None of the 63 Python methods or 7 Rust test functions have been independently run against the exact current main blobs in this session. The current GitHub Actions Rust job completes as failure but exposes no steps/log blob; local cloning is blocked by DNS. **No PASS is claimed.** All stages remain technically open and production approval remains false.

## 2026-12-11 — prune transaction identity and runtime boundary hardening (EXECUTION_PENDING)

- 0.68 `MemoryConsolidator` now binds rollback/finalize to the exact active `ConsolidationPlan` object. A copied or forged plan cannot restore or finalize another active transaction. Current test count: 9.
- 0.70 `CircuitBreaker` validates constructor and mutable state invariants before admission/results. `LoadShedder` validates exact integer capacities/counters, bounds capacity, and serializes both submit and completion. Current test count: 9.
- 0.72 `EvolutionGate.promote` validates candidate ID, exact boolean approval and SHA-256 base digest before dictionary access. Candidate promotion remains serialized. Current test count: 7.
- 0.75 `EphemeralToolSandbox` validates registered callable results as bounded JSON-safe data and rejects oversized or invalid outputs; invocation exceptions are wrapped as a generic StageError without surfacing adapter detail. Current test count: 6.
- Latest Python test inventory by stage: 0.67=9, 0.68=9, 0.69=4, 0.70=9, 0.71=6, 0.72=7, 0.73=6, 0.74=5, 0.75=6, 0.76=4, 0.77=3. Total: **68 authored test methods**.
- Current exact blobs: `scripts/omni_ecosystem_sim.py` `3a63fdedf61b51a39f3308faa13461121749dba1`; `scripts/tests/test_omni_ecosystem_sim.py` `48d36b241a8afe7d94e4fb2a5598e90ccdbea260`.
- These tests are authored and source-inspected, not execution evidence. Current Actions run is failing without exposed step logs; direct clone is unavailable in this container. No PASS claimed and no stage status raised.
## 2026-12-11 — bitemporal finality and provider-key hardening (EXECUTION_PENDING)

- 0.67: permanent memory tombstones now reject new versions under a deleted tenant/memory identity; graph edges require both endpoint records to exist at or before the edge transaction time; temporal neighbor queries deduplicate repeated edge versions. Current count: 10 test methods.
- 0.69: provider IDs are validated before duplicate detection, so malformed/unhashable IDs become a domain `StageError` rather than leaking Python `TypeError`. Current count remains 4 test methods.
- Current exact Python test source inventory: 0.67=10, 0.68=9, 0.69=4, 0.70=9, 0.71=6, 0.72=7, 0.73=6, 0.74=5, 0.75=6, 0.76=4, 0.77=3. Total: **69 authored test methods**. OmniPhys 0.66 has 16 Python and 7 Rust test methods/functions authored.
- Current source blobs: `scripts/omni_ecosystem_sim.py` `3a63fdedf61b51a39f3308faa13461121749dba1` (refresh below after final fetch); `scripts/tests/test_omni_ecosystem_sim.py` `4a9d4a66057f211e4df56541cd345345591b16a6`.
- These are authored tests, not execution evidence. No new PASS or production approval is claimed.
## 2026-12-11 — scheduler watermark concurrency and current source pins (EXECUTION_PENDING)

- 0.68 `ConsolidationScheduler` now validates its constructor and mutable state, serializes due-window reads and completion writes, rejects corrupted watermark/ledger state, and makes concurrent duplicate completion idempotent. Current count: 11 test methods.
- Current Python regression inventory: 0.67=10, 0.68=11, 0.69=4, 0.70=9, 0.71=6, 0.72=7, 0.73=6, 0.74=5, 0.75=6, 0.76=4, 0.77=3. Total: **71 authored test methods**.
- Current source pins: `scripts/omni_ecosystem_sim.py` `ec2705b552d22c96a3e74bc2027313428a7b503b`; `scripts/tests/test_omni_ecosystem_sim.py` `5273b863b751bd983bc9e5ad7f3553dedc8cd614`; `src/omni_phys.rs` `3d3d940845b0547e9cf99fb7676e59b979161074`; `scripts/tests/test_omni_phys_sim.py` `a9177a6eed4fd7c6499c0e29aad265d3caeb8e77`.
- OmniPhys 0.66 inventory at that historical checkpoint: 16 Python and 7 Rust authored tests. The native SQLite concurrency case uses separate SQLite connections but two threads in one process; true process-boundary restart/replay remains open.
- All test counts above are source inventory, not run results. The latest GitHub Actions Rust run is failing without exposed step logs; the current local container cannot resolve GitHub for a clone. No PASS claimed and no production approval.
## 2026-12-11 — reconciled current source after hardening pass (EXECUTION_PENDING)

- 0.67: strict merge event tuple shape and digest; immutable historical tombstones; no post-delete resurrection; transaction-time endpoint admission; test count **11**.
- 0.68: snapshot-digest-bound consolidation plans; exact integer counters; active plan identity for rollback/finalize; RLock across plan/commit/rollback/finalize; scheduler watermark/state validation and concurrent idempotent completion; test count **14**.
- 0.69: provider admission validates provider type/ID before duplicate detection; test count **4**.
- 0.70: locked circuit-breaker state validation, single half-open probe, bounded atomic load shedding, strict adapter return types and retry policy; test count **9**.
- 0.71: iterative Kahn planner with node/edge caps; independent outcome verifier; bounded, locked, fully validated ErrorMemory retry ledger; test count **9**.
- 0.72: evolution candidate admission and promotion validate the entire registry, exact approval input types and capacity; serialized single promotion; test count **8**.
- 0.73: finite invariant checking has bounded predicate/state counts and read-only state; resource accounting is atomic; test count **7**.
- 0.74: bounded iterative causal DAG and immutable equation inputs; interventions may target declared exogenous parents; copied HMAC approvals are rejected through a process-wide one-use nonce registry; test count **9**.
- 0.75: immutable epoch-fenced work leases with capacity/state checks; immutable allowlisted callable registry and bounded JSON input/output; test count **8**.
- 0.76: bounded equality proof graph with iterative union-find path compression; test count **5**.
- 0.77: finite bounded active-inference posterior and beta-0 topology diagnostics; test count **3**.
- Current stage 0.67–0.77 Python test inventory by class: 0.67=11, 0.68=14, 0.69=4, 0.70=9, 0.71=9, 0.72=8, 0.73=7, 0.74=9, 0.75=8, 0.76=5, 0.77=3. Total: **87 authored Python test methods**.
- OmniPhys 0.66 has **16 authored Python test methods and 7 authored Rust test functions**. The Rust durable replay concurrency test uses two SQLite connections in separate threads within one process; separate-process restart/replay remains open.
- Current exact source pins: `scripts/omni_ecosystem_sim.py` `691afbc22cdeb809ff96ced01fde367590417f2c`; `scripts/tests/test_omni_ecosystem_sim.py` `4b2685412599ae2d2925a65f312f6d0791b87135`; `src/omni_phys.rs` `3d3d940845b0547e9cf99fb7676e59b979161074`; `scripts/tests/test_omni_phys_sim.py` `a9177a6eed4fd7c6499c0e29aad265d3caeb8e77`.
- These are authored source tests only. Current Python and Rust test suites have not been independently executed against the exact current blobs. The latest GitHub Actions Rust run had `failure` with no retrievable step logs; the local container cannot resolve GitHub for a clone. **No PASS is claimed, and all stages remain ACTIVE_TECHNICAL_OPEN with production approval false.**
## 2026-12-11 — current source reconciliation after persistence regressions (EXECUTION_PENDING)

- 0.67 now has **12** Python test methods, including a reopen/restart regression proving the SQLite file retains bitemporal memory records and edge/memory tombstones across new `BitemporalGraph` instances.
- Current 0.67–0.77 source inventory: 0.67=12, 0.68=14, 0.69=4, 0.70=9, 0.71=9, 0.72=8, 0.73=7, 0.74=9, 0.75=8, 0.76=5, 0.77=3. Total: **88 authored Python test methods**.
- Current source pins: `scripts/omni_ecosystem_sim.py` `691afbc22cdeb809ff96ced01fde367590417f2c`; `scripts/tests/test_omni_ecosystem_sim.py` `326c1903d923e9e509ac5618a733154a61aff742`.
- OmniPhys 0.66 had **16 Python test methods and 8 Rust test functions** at that historical checkpoint. The eighth native test now spawns the same Rust test executable in a child process to reopen the durable SQLite replay database and assert that the previously admitted nonce/command is denied as replay. Current Rust source blob: `2124132dbdf7cd15d98aed3e9d4401b9f48b00ed`.
- These process/persistence tests are newly authored source, not PASS evidence. No Cargo or Python suite was executed against these exact blobs; no stage status or production approval is raised.

## 2026-12-12 — shared numeric validation and 0.70 correlation hardening (SOURCE_COMMITTED / EXECUTION_PENDING)

- **Shared validator:** `_finite_number(float)` previously recursed into itself indefinitely. Float validation now uses `math.isfinite`; integer range remains bounded to signed 64-bit, and booleans/non-numeric values remain rejected. Added two tests for finite floats, NaN, both infinities, boolean inputs and integer overflow.
- **0.70 CircuitBreaker:** each admitted request now has a validated request ID; callers must supply a fresh ID for every admission. Active requests are tracked in a bounded set (maximum 100,000), duplicate active admissions are rejected, and results must match the admitted request ID. Late responses from calls admitted before OPEN drain only their own IDs and cannot close the breaker. HALF_OPEN allows exactly one correlated probe and rejects stale or mismatched probe results.
- **0.70 regressions:** added request-correlation, duplicate-result, pending-call drain, stale-probe and malformed-state cases. Current stage count is 13 test methods.
- **Current 0.67–0.77 test inventory:** 110 stage test methods plus 2 shared numeric-validation tests. Counts: 0.67=17, 0.68=17, 0.69=5, 0.70=13, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- **0.66 inventory at that historical checkpoint:** 16 Python test methods, 15 Rust unit-test functions and one Rust TCP/Zenoh integration test were authored in their respective source suites.
- Added explicit CI commands in `.github/workflows/rust.yml`: focused Python tests for 0.66–0.70, `cargo check --locked --features zenoh --lib`, `cargo test --locked --features zenoh --lib omni_phys::tests -- --test-threads=1`, and `cargo test --locked --features zenoh --test omni_phys_zenoh_sim -- --test-threads=1`. The latter test uses two loopback Zenoh sessions and asserts exact simulation envelope content, no publication on unauthenticated admission and no publication on replay. It is authored source only; it has not executed in this session.
- Current source pins: `scripts/omni_ecosystem_sim.py` `952bd443302d6514638d2ed5e9981c7b1c7aaf1d`; `scripts/tests/test_omni_ecosystem_sim.py` `064f8b0d484e6727eb26961f9d6b8822f291e850`; `scripts/tests/test_omni_phys_sim.py` `a9177a6eed4fd7c6499c0e29aad265d3caeb8e77`; `src/omni_phys.rs` `fac897bde38c200eff976f2a9c8b93b9603168d9`; `src/transport/mod.rs` `253fb7deefe5d84256919abc4ee62b92ed3cf6da`; `tests/omni_phys_zenoh_sim.rs` `b88f89d3ecc04485a3f7226dd40c7ddbd88fee63`; workflow `.github/workflows/rust.yml` blob `8f9f92373946e3f539c2b434c81fe9da265d64b0`.
- The new GitHub Actions run for commit `48da48e3cd6c62d8e5107f2e8a5cd4c9a3d3e6ad` completed as `failure` in 3 seconds with `runner_id=0`, an empty step list and unavailable job logs (`BlobNotFound`). The result does not identify a source/test failure and provides no execution evidence. This environment has no local `cargo`/Rust toolchain. **No Python PASS, Cargo PASS, Zenoh runtime PASS or production approval is claimed.**
- Remaining 0.70 availability risk: the breaker is process-local and deliberately fails closed while pre-open requests remain outstanding. A request that never returns can keep the breaker OPEN; the typed `timeout_ms` policy is not an OS-enforced cancellation mechanism. Distributed breaker coordination and production request lifecycle integration remain open.
- All stages remain `ACTIVE_TECHNICAL_OPEN`; `production_approved=false`.


## 2026-12-23 — SQLite connection synchronization and request-id completion fencing (SOURCE_COMMITTED / EXECUTION_PENDING)

- **0.67 shared SQLite connection:** `BitemporalGraph.as_of()` now holds the same re-entrant connection lock used by writers for the complete execute/fetchall operation. `close()` also serializes on this lock. The graph-neighbor temporal query now enforces the same positive signed-64-bit bound as memory queries. Added two tests: deterministic read-vs-lock exclusion and timestamp overflow denial.
- **0.70 CircuitBreaker replay boundary:** admitted request IDs are now retained in a bounded process-local seen ledger (1,000,000 IDs). Re-admitting a completed ID is denied, and the ledger fails closed when full. This prevents a caller from reusing a request ID after the first result has been consumed.
- **0.70 LoadShedder idempotency:** submit/complete now require request IDs. Active and queued IDs are tracked separately; queued promotion is FIFO; a completion must match an active ID. Duplicate submissions and repeated/late completions cannot decrement another request's in-flight count. Seen IDs are retained up to 1,000,000; overflow fails closed. Request IDs are process-lifetime unique within the simulator.
- **New regression coverage:** 0.67=19 test methods, 0.70=15 test methods. Current 0.67–0.77 source inventory is **114 stage test methods plus 2 shared numeric-validation tests** (116 total): 0.67=19, 0.68=17, 0.69=5, 0.70=15, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `3d493ca003a3da92920e968556f40d1c8ecd031e`; `scripts/tests/test_omni_ecosystem_sim.py` `dd741dd0fcf1f9b467854aab27f6ebe2df563156`.
- The focused CI commands already cover both changed test classes and the OmniPhys Zenoh feature tests. The most recent available GitHub Actions jobs in this repository return immediate infrastructure failure without step records (`runner_id=0`, `steps=[]`); remote Hugging Face test execution was also unavailable in this session (HTTP 402). **No Python PASS, Cargo PASS or Zenoh runtime PASS is claimed.**
- The local simulator's request-seen ledgers are intentionally process-local and bounded; they are not distributed replay consensus or durable exactly-once delivery. Production deployments still require durable/cluster-wide identity fencing, timeouts enforced by the execution host, and operational recovery policy.
- 0.66–0.70 remain `ACTIVE_TECHNICAL_OPEN`; `production_approved=false`.


## 2026-12-23 — cross-instance memory write race and deterministic route exploration (SOURCE_COMMITTED / EXECUTION_PENDING)

- **0.67 cross-instance SQLite:** added a regression with two independent `BitemporalGraph` connections targeting the same WAL database. Concurrent identical writes must both return the same digest and persist one visible record; concurrent conflicting contents sharing a tenant/memory/transaction identity must yield exactly one accepted and one denied write. Stage 0.67 now has 20 authored tests.
- **0.69 deterministic epsilon exploration:** exploration now selects a seed-derived alternative index across all eligible non-primary providers, rather than always selecting the second-ranked offer. The `exploration` result is false when only one provider is eligible. Added a regression proving selection of a lower-ranked third provider with a fixed seed and correct single-provider behavior. Stage 0.69 now has 6 authored tests.
- **Current 0.67–0.77 source inventory:** 124 stage test methods plus 2 shared numeric-validation tests (126 total). Counts: 0.67=20, 0.68=18, 0.69=6, 0.70=22, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `7df2697d03bd20271eece0910b238a0d2bcc750a`; `scripts/tests/test_omni_ecosystem_sim.py` `ba862edc600215e1c5372c4847377bfcd0bac8fe`.
- **Execution status:** no exact-source Python or Cargo test has been executed in this session. The last Rust CI run at `cd93b7737eb44d38ef2249edd7cbc8aa475928b3` failed in approximately six seconds with `runner_id=0`, empty steps and unavailable logs; a remote CPU test job was unavailable due HTTP 402. No PASS is inferred from authored tests.
- These local models still do not provide cross-host consensus, durable distributed request-ID tombstones, statistically validated online routing or hardware integration. All remain explicit open acceptance items; `production_approved=false`.


## 2026-12-23 — bounded request-ledger hot path (SOURCE_COMMITTED / EXECUTION_PENDING)

- **0.70 CircuitBreaker:** the seen-ID history is now private and bounded to 1,000,000 IDs. State validation checks collection types/capacities without scanning the full history on every request. Completion also requires membership in both the active set and seen history.
- **0.70 LoadShedder:** the FIFO queue now uses `collections.deque` (`popleft` promotion) rather than list `pop(0)`. State validation checks bounded collection sizes and counter/collection agreement without a linear scan on every admission. Each completion must match an active ID also present in the seen ledger; promoted IDs are validated before mutation.
- Added a regression proving that active IDs not present in the seen ledger cannot be completed. Stage 0.70 now has **16** authored test methods.
- Current 0.67–0.77 source inventory: **117 stage test methods plus 2 shared numeric-validation tests (119 total)**. Counts: 0.67=20, 0.68=17, 0.69=6, 0.70=16, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `6f976fb94d38bcee83463966672ba6173b9d742e`; `scripts/tests/test_omni_ecosystem_sim.py` `2f1125675ed6d06fc53aae12fd63e4f04c774956`.
- These changes reduce per-request validation to bounded O(1) collection checks plus O(1) identifier membership; queue promotion is O(1). The retained seen-ID ledgers still cap at 1,000,000 and fail closed at capacity. They remain process-local simulation state, not distributed exactly-once delivery.
- No exact-source Python or Cargo test has been executed. Latest GitHub Actions jobs continue to terminate with `runner_id=0`, empty steps and unavailable logs. `production_approved=false`.


## 2026-12-23 — fail-closed queue completion mutation ordering (SOURCE_COMMITTED / EXECUTION_PENDING)

- 0.70 `LoadShedder.complete()` validates the next FIFO queue identity and its seen-ledger membership **before** removing the completed active request or changing counters. A malformed queue entry therefore cannot partially release capacity.
- Added a regression which corrupts the queued ID, attempts completion and asserts the active request/counters remain unchanged. Stage 0.70 now has **17** authored tests.
- Current 0.67–0.77 source inventory: **118 stage test methods plus 2 shared numeric-validation tests (120 total)**. Counts: 0.67=20, 0.68=17, 0.69=6, 0.70=17, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `42984bfc016aa6271eabbf125c7118b5acddda7b`; `scripts/tests/test_omni_ecosystem_sim.py` `7e341e63ad172468cdce830da79042effe76fd0f`.
- Execution remains pending: GitHub Actions has no runner/step logs in this repository at the current head; local Cargo/Rust are unavailable and the remote CPU job was denied. No PASS is inferred.


## 2026-12-23 — focused test gate ordering

- Moved the 0.66–0.70 Python regression commands to immediately after checkout in `.github/workflows/rust.yml`, before the external Tree-sitter installation. The tests themselves depend only on the Python standard library.
- Workflow source blob: `edfd4c18c395088bab8da624a8a63861b09f5a98`.
- The push run for current head `bac4aab91253ccacff506307b7789db7aa23a057` still failed before runner allocation (`runner_id=0`, `steps=[]`); logs are unavailable. This is infrastructure failure, not evidence that the source tests passed or failed.


## 2026-12-23 — deterministic read-lock regression synchronization

- The 0.67 shared-connection read-lock test now signals an `Event` immediately before invoking `as_of()`. The test waits for that signal while holding the connection lock, then confirms the read is blocked until release. This removes a false-positive possibility caused by thread startup scheduling.
- Test inventory is unchanged: 0.67=20, 0.70=17, 118 stage test methods plus 2 shared numeric-validation tests (120 total).
- Updated test source pin: `scripts/tests/test_omni_ecosystem_sim.py` `ba862edc600215e1c5372c4847377bfcd0bac8fe`.
- Test remains authored/execution-pending; no Python PASS is claimed.


## 2026-12-23 — immutable CircuitBreaker active-request view (SOURCE_COMMITTED / EXECUTION_PENDING)

- 0.70 no longer exposes the mutable in-flight request set directly. The dataclass stores it as `_in_flight_ids`; public `in_flight` returns an immutable `frozenset` snapshot. This prevents callers from injecting phantom active IDs which could keep the breaker unavailable or corrupt completion accounting.
- Added a regression proving the snapshot cannot be mutated and the public property cannot be reassigned, while legitimate completion still empties the view. Stage 0.70 now has **18** authored tests.
- Current 0.67–0.77 source inventory: **119 stage test methods plus 2 shared numeric-validation tests (121 total)**. Counts: 0.67=20, 0.68=17, 0.69=6, 0.70=18, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `035be95209e54ff51af22ea33f30ec5f047ee9d9`; `scripts/tests/test_omni_ecosystem_sim.py` `974de2360085da4b99df246e1a036979a9ad57e6`.
- Tests remain authored/execution-pending. GitHub Actions has no runner/step logs; no Python/Cargo PASS or production approval is claimed.


## 2026-12-23 — monotonic deadline enforcement in OmniContract (SOURCE_COMMITTED / EXECUTION_PENDING)

- 0.70 `execute_bounded()` now uses an injectable monotonic nanosecond clock (default: `time.monotonic_ns`) and a single absolute deadline derived from `timeout_ms`. All attempts and retries share the same deadline; an attempt cannot reset the budget.
- The simulator checks the clock before and after each dependency call. It returns `DEPENDENCY_TIMEOUT` when the dependency returns after the budget, rejects clock regression/non-integer clocks with `DENY_INVALID_CLOCK`, and distinguishes transient `TimeoutError`/`ConnectionError` from an invalid callback result such as `None`.
- Four deterministic tests cover in-budget success, dependency overrun, monotonic clock regression, invalid `None` result and transient connection retry within a shared deadline (the tests are grouped into four test methods).
- Stage 0.70 now has **22** authored tests. Current 0.67–0.77 source inventory: **123 stage test methods plus 2 shared numeric-validation tests (125 total)**. Counts: 0.67=20, 0.68=17, 0.69=6, 0.70=22, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `42984bfc016aa6271eabbf125c7118b5acddda7b`; `scripts/tests/test_omni_ecosystem_sim.py` `7e341e63ad172468cdce830da79042effe76fd0f`.
- **Limit:** the callback is synchronous and cannot be forcibly interrupted. This simulator detects an overrun only after the callback returns; actual production cancellation/deadlines must be enforced by the host transport/runtime. No deadline PASS or production approval is claimed.


## 2026-12-23 — OmniPhys signed identity/key-separation follow-up

The current 0.66 inventory supersedes earlier checkpoint counts: **21 Python test methods, 19 Rust unit-test functions and 1 Rust TCP/Zenoh integration test**. The Rust and Python contracts now bind identity proofs to a credential digest and use a distinct identity-verification key, separate from the capability-signing key. The Rust constructors and Python simulator reject key reuse. Exact source pins and open provisioning risks are documented in the [OmniPhys audit](STAGE066_OMNIPHYS_SIMULATION_2026-12-10.md). No execution PASS is claimed.


## 2026-12-23 — OmniPhys foreign-issuer key rejection

0.66 now has 22 authored Python test methods, 20 Rust unit-test functions and 1 Rust TCP/Zenoh integration test. New negative cases reject an identity proof signed with a different issuer key in both language models. All are source inventory, not executed results.


## 2026-12-23 — future cache access timestamps denied in OmniSleep

- 0.68 `MemoryConsolidator.plan()` now fails closed if any retained cache entry has `last_access > now`. A future timestamp previously produced a negative age, which was clamped to zero and could keep an entry artificially fresh.
- Added a regression with `created_at=100`, `last_access=101`, and `plan(now=100)`; plan creation must raise `StageError`.
- Stage 0.68 now has **18** authored tests. Current 0.67–0.77 source inventory: **124 stage test methods plus 2 shared numeric-validation tests (126 total)**. Counts: 0.67=20, 0.68=18, 0.69=6, 0.70=22, 0.71=12, 0.72=9, 0.73=8, 0.74=11, 0.75=10, 0.76=5, 0.77=3.
- Current source pins: `scripts/omni_ecosystem_sim.py` `577d67252ece92e5c16536ac23b9016dd213ed73`; `scripts/tests/test_omni_ecosystem_sim.py` `3366900a9f9977106b087ec389bbd33c2f5136b0`.
- Test is source-authored and not yet executed. Stage 0.68 remains `ACTIVE_TECHNICAL_OPEN`; no PASS or production approval is claimed.


## 2026-12-23 — SQLite read-lock contention test made deterministic

- The stage 0.67 shared-connection regression now uses an observed re-entrant test lock. The test waits for the reader thread to attempt acquisition while the writer/test thread holds the lock, then confirms the query remains blocked until release. This replaces a startup-only event which could signal before the reader reached the lock.
- Updated source pin: `scripts/tests/test_omni_ecosystem_sim.py` `3366900a9f9977106b087ec389bbd33c2f5136b0`.
- Test inventory unchanged: 0.67=20; 0.68=18; 0.69=6; 0.70=22; 0.71=12; 0.72=9; 0.73=8; 0.74=11; 0.75=10; 0.76=5; 0.77=3, plus 2 shared numeric-validation tests. The suite remains execution-pending.
