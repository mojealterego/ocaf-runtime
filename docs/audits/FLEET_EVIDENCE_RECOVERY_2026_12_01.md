# Fleet CAS offline recovery

Base fa1e9f69d33c1b2ecc5f020e98bb6598c8d234ab. TESTED_LOCAL_PARTIAL; no execution or production certification.

New standalone maintenance module scripts/fleet_evidence_recovery.py restores an operator-selected SHA-256 object from a verified copy. Missing objects are published without overwrite; a valid object is left intact. Explicit --repair-corrupt is required for a corrupt regular file. Its original inode is preserved under a unique .corrupt-* name, synced before canonical replacement. Input reads use 1 MiB blocks, bounded to 1 GiB, regular-file and no-follow admission, metadata fencing, file and directory fsync. Directory flock serializes cooperating recovery operations only. Stop all CAS writers before invocation; previous CAS writers do not take this lock. The expected digest must come from a trusted receipt or operator record; this tool does not verify receipt signatures or write SQLite. Re-run the CAS audit after recovery.

Usage: python3 scripts/fleet_evidence_recovery.py --cas-dir CAS --backup VERIFIED_COPY --expected sha256:DIGEST
Add --repair-corrupt only for an explicitly authorized damaged object.

Evidence: Linux, Python 3.13.5. Tested Git blobs: source 1583f741e89e7317a3577c681e5bb08ba7211e48, tests 516834077bf8636ac5ab059ee062d7ca83c2ff6d.
- python -m unittest discover -s scripts/tests -p test_fleet_evidence_recovery.py -v: RED import ERROR, module absent; SHA-256 1d74c607f63e453668e4fb5a03f94411cf5509707351c41a409bc5355ec06831.
- Same command GREEN 8/8 PASS; SHA-256 a4f0c753c4cab369fb9fe505fef48bd2a8c0282895393054920cfc4b2550e41c.
- python -O -m unittest discover -s scripts/tests -p test_fleet_evidence_recovery.py -v: 8/8 PASS; SHA-256 784157c02451b2aa85164dfb5a65b3377cad1f304a6a9d16bffdad5678222807.
- python -m py_compile scripts/fleet_evidence_recovery.py scripts/tests/test_fleet_evidence_recovery.py: success.
- Actual CLI, temporary directory and fixture: RESTORED_MISSING then ALREADY_VALID, cmp backup vs canonical success; SHA-256 94be4d4cbc80dc5a59e661a12721cbc66b80dde610672875898bcd657afa2915.

Tests use real filesystem, 1.2 MB fixture, directory lock and injected replace failure. No actual power-cut test. Parent directories and backup digest must be trusted; noncooperating or privileged writers are not fenced, and quarantine is not WORM. A post-replacement sync failure is an uncertain durability result, not rollback. Failure may leave quarantine; abrupt termination may leave staging files. Oversized corrupt objects and nonregular objects are refused. No automatic GC or backup creation, no rollback checkpoint or key rotation, no OM Engine integration. Full checkout blocked by DNS, cargo unavailable; no full regression or manual CI dispatch. No status elevation. Logs retained locally.
