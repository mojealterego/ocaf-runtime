# Fleet evidence content-addressed artifact retention

Base 30c68e1fddc392e3fa933ea540faf663f0619274. TESTED_LOCAL_PARTIAL; no execution or production certification.

The existing signed receipt admission can now optionally retain artifact and both logs using --cas-dir EXISTING_DIRECTORY. Files are streamed in bounded 1 MiB blocks, verified against signed SHA-256, checked for stable file identity, fsynced and published using a non-overwriting hard link. Existing CAS entries are verified rather than overwritten. New objects use sha256-<hex> names and mode 0400. A successfully retained bundle adds a retained_files row (receipt ID and absolute operator-selected store path) within the same SQLite transaction as receipt and verified_files rows. Signed digest claims and byte counts identify all three CAS objects. No upgrade of old admissions. Legacy CLI without --cas-dir retains existing behavior.

Usage: python3 scripts/fleet_evidence_receipts.py admit-files --db DB --policy POLICY --receipt RECEIPT --component OCAF-AGENT-001 --source-commit COMMIT --artifact ARTIFACT --build-log BUILD_LOG --test-log TEST_LOG --cas-dir EXISTING_DIRECTORY

Evidence (Linux, Python 3.13.5, cryptography 46.0.4):
Base source blobs matched: receipts 2ce2c007995e83ee2f287ac4e380d541099efa75, storage 1e400ed2df37331d24c94103e81c477c25231fbb, deadline tests 9eea87489b2b1f548a124940dd840fd92a9498a7.
Tested new blobs: storage 1f9041340a82a17cf22ad2e366ad3371b44574c5, receipts a02ed94c0b8af436a6568fed49f2fbb24bbdc092, tests b3f39b80db6ffa856db63d0b02e0cfb3d99e9118.
- python -m unittest discover -s scripts/tests -p test_fleet_evidence_cas.py -v: RED 7 methods, 8 errors (including subtests, feature absent), exit 1. Log SHA-256 750a85af3d829dd63aa3a6a23f0642cbaff771fe602d8c03e0c0db95f6ae1511.
- Same command GREEN 7/7 PASS, exit 0. Log SHA-256 edbf88d6ea02c2339660089111a787d4753a5f01b9b912b4d9a802780c5d5250.
- python -O -m unittest discover -s scripts/tests -p 'test_fleet_evidence_*.py' -v: available local CAS and deadline suites 12/12 PASS, exit 0. Log SHA-256 809161e0cfaceeff2121aff7a5f9821a533e6456c4b9817ec62c88e4bd8c2be6.
- python -m py_compile scripts/fleet_evidence_storage.py scripts/fleet_evidence_receipts.py scripts/tests/test_fleet_evidence_cas.py: exit 0.

Real filesystem, fixture bytes (including 1.2 MB multi-block object), SQLite and Ed25519; fault injection for publication error. No actual agent build or test run. PASS_SIGNED_RECEIPT_AND_CAS_ONLY is limited to authenticated claims and retained bytes. CAS publication precedes SQLite admission, so failed admission may leave valid unreferenced objects; there is no distributed transaction or garbage collection. A trusted stable directory and operator-controlled permissions are required; mode 0400 is not WORM or protection from a privileged owner. No quota, offline backup, distributed durability or re-verification of all retained objects on later admission. New CLI option not separately exercised in a subprocess this session. Full checkout blocked by DNS; no full regression or Rust build. No CI dispatch, no production deployment, no status elevation. Logs retained locally.
