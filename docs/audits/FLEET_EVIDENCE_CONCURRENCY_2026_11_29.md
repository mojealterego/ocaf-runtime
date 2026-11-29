# Fleet evidence writer concurrency and snapshot fencing

Base 6e1185c0fc3218eaee7d56dd085587427be1f9d6. TESTED_LOCAL_PARTIAL; fleet 111 agents + 33 swarms, evidence pipeline. No agent execution or production acceptance.

Cooperating local writers acquire a nonblocking exclusive directory flock before collecting. The same directory is intentionally serialized across destinations; no removable lock file. The bounded snapshot fingerprint contains device, inode, size, nanosecond mtime/ctime and SHA-256 bytes. It is captured before collection and compared immediately before atomic replacement. Symlink and nonregular destinations are refused; missing destination is a distinct version. Existing atomic file and directory fsync behavior is preserved.

Linux, Python 3.13.5. Full original module Git blob e85745aa844c043a8a357cfa406d39cd2c027e57 reconstructed exactly; changed module ccd1d962009739d5d5b767d525a99ff9a193a7ca; new test blob 1c095291d79759727aa040e87cff7473d2d2baf9. Previous persistence test blob 393fef4195dc075e09e1b696a4c3a8a98b9d0730 reconstructed exactly.
- python -m unittest discover -s scripts/tests -p test_fleet_evidence_concurrency.py -v: RED exit 1, five failures in six tests; log SHA-256 981db132583b83194b57b9a457357d36793cc4335b5c642737ee41d6d91e6552.
- Same command GREEN 6/6 exit 0; log SHA-256 3209475b91f9d672dce02cbe5bbf9f064108215915344ed75cff3088c50d82a9.
- python -O -m unittest discover -s scripts/tests -p test_fleet_evidence_concurrency.py -v: 6/6 exit 0; log SHA-256 8f29dcbcc84ee73962ed39563e9c0d6a5d59baff982eea40895641cae8225b4a.
- python -O -m unittest discover -s scripts/tests -p 'test_fleet_evidence_*.py' -v: 12/12 exit 0 (concurrency and persistence suites only locally); log SHA-256 444961f82a7a5935fa1f3341981a326fedaa7562563bbed3af9640ce1868ae4e.
- python -m py_compile scripts/evidence_pipeline.py scripts/tests/test_fleet_evidence_concurrency.py: exit 0.

Real local filesystem and subprocess holding the directory lock; fixture registries, deterministic external change injection. Advisory locks protect cooperating processes only; an uncooperative writer can still race between final check and rename. Trusted, stable output directory required; no distributed or network filesystem guarantee. Sequential collection can replace earlier evidence; receipt retention and authentication remain separate open work. Platforms lacking safe flock fail closed on collection; Windows collection unsupported by this change. Native non-Linux behavior not verified. Full repo checkout blocked by DNS, cargo unavailable, full regression and actual execution not verified. No status uplift, no manually dispatched CI. Logs retained locally in session.
