# Fleet retained CAS read-only audit

Base 124babfacd62ed9b8c66e8a2f20584a3b9c4d7a1. TESTED_LOCAL_PARTIAL; no execution certification.

New executable module scripts/fleet_evidence_cas_audit.py audits one operator-selected local ledger/store. It opens SQLite read-only with a consistent read transaction, matches the pinned policy, rejects dangling metadata and noncanonical or invalid signed receipts, re-verifies signatures at the stored historical admission timestamp, checks store binding and retained object digest/size through a directory descriptor, and deduplicates reads. It counts unretained receipts and unreferenced regular CAS-shaped entries separately. No object is deleted or modified. Empty or legacy-only ledgers return NO_RETAINED_EVIDENCE and exit 1. Successful retained-object audit returns PASS_CAS_INTEGRITY_ONLY, not execution or deployment certification.

CLI: python3 scripts/fleet_evidence_cas_audit.py --db DB --policy POLICY --cas-dir EXISTING_DIRECTORY
Optional limits: --max-receipts (maximum 10000), --max-bytes (maximum 16 GiB unique verified bytes), --max-entries (maximum 100000). Limits exceeded fail closed. SQLite length limit 1 MiB and connection timeout 5 s; not a hard end-to-end deadline.

Local evidence: Linux 6.18.64 x86_64, Python 3.13.5, SQLite 3.46.1, cryptography 46.0.4. Both complete base modules reconstructed and Git hashes matched: storage 1f9041340a82a17cf22ad2e366ad3371b44574c5, receipts a02ed94c0b8af436a6568fed49f2fbb24bbdc092. New tested blobs: source be5bc6d4955d0f0f65e2e5373ded64630d837d03, tests b59b8602db5e6f686ca2e0941a49a612976f624b.
- python -m unittest discover -s scripts/tests -p test_fleet_evidence_cas_audit.py -v: RED import ERROR (feature absent), exit 1; SHA-256 1407f523e18117d0c0540a0f610f705b31b59a665c25e3e6fbbd6603b29a9e0f.
- Same command GREEN 9/9 PASS, exit 0; SHA-256 c3b27e8a118b2dfdd4047b9f4ae3a4c84f742a4e00db7e2e93fdb9ddd24a3299.
- python -O -m unittest discover -s scripts/tests -p test_fleet_evidence_cas_audit.py -v: 9/9 PASS, exit 0; SHA-256 421fce0391c0699290a49d774884d6327b218c9539f1864abd8353300d0b2876.
- python -m py_compile scripts/fleet_evidence_cas_audit.py scripts/fleet_evidence_receipts.py scripts/fleet_evidence_storage.py scripts/tests/test_fleet_evidence_cas_audit.py: exit 0.

Real Ed25519, actual CAS admission, SQLite and filesystem, three CLI subprocess invocations; deterministic fixture keys/clock. Read-only test compares DB bytes before/after. Tests cover tampering, missing file, symlinks, invalid time, policy, sizes, orphan metadata, budgets and empty ledger. No real agent executions. Full checkout blocked by DNS, cargo unavailable, full regression not run. No manual CI dispatch.

Limits and decisions: historical admitted_at is locally stored, not a signed trusted timestamp. A coherent deletion/rollback of entire ledger rows or retention metadata cannot be detected without an external checkpoint. The audit verifies the objects actually read, not future integrity, global fleet completeness or log semantics. It uses a single explicitly selected store; mixed-store ledgers fail binding. Unreferenced candidate counts are snapshot-relative (other ledgers or concurrent writers may still reference them); no GC safety inference. Unreferenced objects and other entries are not cryptographically audited. Trusted stable parent directories and database remain required. No WORM, offsite recovery, key rotation, OM Engine integration, production deployment or status elevation. Logs retained locally.
