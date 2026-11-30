# Fleet signed receipt admission (Ed25519)

Base 353c6997ef8f97a25e831448e791788bf65e9eb9. TESTED_LOCAL_PARTIAL. No agent execution, certification or release acceptance.

Existing Python cryptography dependency (also used by stage040 quorum gate); no private keys required at verifier. Domain-separated Ed25519 over compact sorted ASCII JSON, strictly validated payload and operator-controlled fleet trust policy. Policy pins tenant, fleet and public keys; every configured key is trusted for this entire fleet. Receipt binds component ID, expected source SHA, artifact/build-log/test-log SHA-256 claims, PASS claims, unique 128-bit receipt ID, issue and expiration Unix seconds (max 86400 s). SQLite stores canonical envelope and admission time atomically under a unique receipt ID; trust fingerprint pinned at explicit initialization. Missing ledger is never automatically recreated. No in-place key rotation yet.

CLI:
- python3 scripts/fleet_evidence_receipts.py init --db DB --policy POLICY
- python3 scripts/fleet_evidence_receipts.py admit --db DB --policy POLICY --receipt RECEIPT --component OCAF-AGENT-001 --source-commit COMMIT

Policy object: schema=1, tenant, fleet, keys mapping signer IDs to 32-byte lowercase hex public keys. Envelope object: payload and lowercase hex 64-byte signature. See FIELDS and tests for exact v1 payload contract. Signer signs DOMAIN (including NUL) plus sorted compact ASCII JSON of the payload. Operator supplies trusted expected component and source SHA. No production signing key generated or stored.

Test evidence: Linux Python 3.13.5, cryptography 46.0.4; actual SQLite and Ed25519, deterministic fixture keys and clock, four concurrent threads using separate database connections.
- python3 -m unittest discover -s scripts/tests -p test_fleet_evidence_receipts.py -v: RED import ERROR (new module absent), log SHA-256 5273eb930e561745818bac8611f715fcd0cc78ddf60d25cd5cc9fba74c7f637a.
- Same command GREEN 9/9 PASS, log SHA-256 24d1722f692199d04d99032022a5b14654da2f1772c3ed302b6061a5b1f9c58d.
- python3 -O -m unittest discover -s scripts/tests -p test_fleet_evidence_receipts.py -v: 9/9 PASS, log SHA-256 61052057a539a8068e26e6a427e24125b1b538e1e83d0c5a0ce5a16b4b4d1725.
- python3 -m py_compile scripts/fleet_evidence_receipts.py scripts/tests/test_fleet_evidence_receipts.py: completed successfully.
Tested Git blobs: source 453eb91cf12caaeffe8e16ceab376f5e87cff527; tests d0adab9a98693566f0819b80f5c7b4fe7595f332.

Limitations: PASS_SIGNED_RECEIPT_ONLY authenticates claims, not build/test execution or artifact/log bytes. CLI not exercised end-to-end; local test suite directly exercises library. No actual integration with evidence collector or OM Engine; no production trust roots or signing service. Trusted stable parent directory and database permissions required; operator rollback/deletion of database or clock manipulation not protected; distributed replay and key rotation/revocation not implemented. Receipt ledger grows without pruning. No full repository regression or Rust compilation (local DNS unavailable and cargo missing). No CI dispatch or production deployment. Historical acceptance statuses unchanged. Logs retained locally in session.
