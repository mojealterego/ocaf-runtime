# Fleet evidence snapshot retention and artifact byte integrity

Base 2f56c6652411c9f2b58d418939266125be5b4d84. TESTED_LOCAL_PARTIAL. No runtime or production certification.

Local content-addressed archival of exact previous snapshot bytes, non-overwriting hard-link publication, file/directory fsync, idempotent byte comparison, rejection of corrupt or symlink archive entries, regular-file admission and bounded reads. Opt-in collector --archive-dir under existing writer lock and snapshot fencing; a failed archive prevents replacement. The directory must exist and be distinct from the output directory. Standalone CLI verify-artifact streams SHA-256 for an operator-supplied expected digest (default 1 GiB maximum); PASS_ARTIFACT_BYTES_ONLY does not prove provenance or execution. Snapshot bound 4 MiB.

Usage (trusted directories and expected digest):
- python3 scripts/evidence_pipeline.py collect --output /var/lib/ocaf/current/evidence.json --archive-dir /var/lib/ocaf/archive
- python3 scripts/fleet_evidence_storage.py archive SOURCE ARCHIVE_DIR
- python3 scripts/fleet_evidence_storage.py verify-artifact ARTIFACT sha256:DIGEST

Linux, Python 3.13.5. Original full collector reconstructed exactly (Git blob ccd1d962009739d5d5b767d525a99ff9a193a7ca). Tested collector 6e8fcf265dc39e7f146925264076902b36c6f464; storage 1e400ed2df37331d24c94103e81c477c25231fbb; tests e91b72850cd367d3bc317544724b1587ea571623.
- python3 -m unittest discover -s scripts/tests -p test_fleet_evidence_storage.py -v: initial RED missing module; eight focused tests GREEN.
- Same command integration RED 3 ERROR (missing archive_dir argument), log SHA-256 798754d2e413a0faa35cf8e613ac9773ff1e480c99fc37646d6ef35b2b28a7d5.
- Same command integration GREEN 12/12 PASS, log SHA-256 42295f6cdcef2f0a7c078ab0acb5aa24b51cd9a721890d602d95332e565c14df.
- python3 -O -m unittest discover -s scripts/tests -p test_fleet_evidence_storage.py -v: 12/12 PASS, log SHA-256 39fd7fbb709d0c7c20e03981a76343699bdb7883aba559c4fe622f019ecd9d77.
- python3 -m py_compile scripts/evidence_pipeline.py scripts/fleet_evidence_storage.py scripts/tests/test_fleet_evidence_storage.py: exit 0.

Actual local filesystem, real artifact bytes (small WASM header fixture, not executed), actual CLI subprocess, fixture registries, injected link failure. No full repo regression, native Rust build or CI run verified (local GitHub DNS and cargo unavailable). Legacy collect without archive flag unchanged; opt-in retention not mandatory across all consumers. Archive is not WORM storage; operator permissions, trusted/stable parent directories, quotas/retention, offsite recovery and distributed writer exclusion remain separate. Verification covers bytes read, not later execution or trusted signature. No cryptographic receipt signing, no OM Engine integration, no status uplift. Logs stored locally for this session.
