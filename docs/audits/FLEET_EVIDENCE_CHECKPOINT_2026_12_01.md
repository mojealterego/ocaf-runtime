# Fleet ledger independent checkpoint anchor

Base 957842297e07723b62f91a2a321dc860bce8c9b9. TESTED_LOCAL_PARTIAL; no execution or production certification.

New standalone module scripts/fleet_evidence_checkpoint.py creates a deterministic canonical JSON checkpoint from one SQLite read transaction and verifies append-only extension of anchored receipt identities. Row hashes bind exact envelope SHA-256, admission timestamp, verified file byte counts, retained store path and receipt identity; checkpoint binds trust fingerprint. Missing or changed anchored rows, orphan metadata, incorrect trust, malformed inputs and resource limit violations fail closed. Export uses fsynced temporary file and non-overwriting hard-link publication. Verification requires an independently trusted SHA-256 checkpoint digest; it never creates or advances an anchor automatically.

Usage:
- python3 scripts/fleet_evidence_checkpoint.py create --db DB --checkpoint NEW_FILE --trust-fingerprint TRUST_HEX
- Securely retain the returned checkpoint_sha256 outside the rollback domain of the ledger/checkpoint.
- python3 scripts/fleet_evidence_checkpoint.py verify --db DB --checkpoint FILE --trust-fingerprint TRUST_HEX --expected sha256:TRUSTED_DIGEST

Use the existing signed receipt and CAS audit before creating an anchor. PASS_CHECKPOINT_EXTENSION_ONLY authenticates continuity relative to the independently pinned digest, not signatures or actual artifact bytes. Verify the newest trusted anchor before exporting a successor; do not overwrite or implicitly trust a freshly computed digest. This is a digest anchor, not a signed timestamp or remote witness. No external anchor service was provisioned.

Evidence: Linux, Python 3.13.5. Tested source blob b0f815fc713b157429770863ad6ad0e86ea404ea; tests 4a296740763a6e4e32a1725d1574d3c29d197c16.
- python -m unittest discover -s scripts/tests -p test_fleet_evidence_checkpoint.py -v: RED import ERROR (module absent), exit 1; SHA-256 791246c492121aa6b230d004649b7787581a51a727c1e1201ad169fbb59032ff.
- Same command GREEN 9/9 PASS, exit 0; SHA-256 c06838102b3f803d4af189e133f8fa369a611f841a047a3d61981156d24309e1.
- python -O -m unittest discover -s scripts/tests -p test_fleet_evidence_checkpoint.py -v: 9/9 PASS, exit 0; SHA-256 1e9b62866bd7876cb72a6e9b23d609316635498b48af19de3a886a25b0d409a1.
- python -m py_compile scripts/fleet_evidence_checkpoint.py scripts/tests/test_fleet_evidence_checkpoint.py: exit 0.

Real SQLite and filesystem, schema-compatible fixture rows (not signed admissions), actual restoration of older database bytes, tampering, read-only verification and two CLI verify subprocesses. No CLI create subprocess, no live receipt pipeline or CAS integration. Bounded 10000 receipts, 64 MiB total envelope bytes, 2 MiB checkpoint, SQLite length limit 1 MiB. No hard end-to-end deadline. Trusted stable parent directories required. A simultaneous rollback of the ledger and the independent trust anchor, loss of data after the last anchor, or unanchored new invalid receipts cannot be detected by this mechanism alone. Metadata for anchored receipts cannot be upgraded in place; a future explicit migration protocol is required. No automatic GC, key rotation, OM Engine integration or production deployment. Git clone DNS unavailable and Cargo absent; no full checkout/regression, no manual CI dispatch, no roadmap acceptance elevation. Logs retained locally.
