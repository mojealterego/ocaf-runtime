# Fleet evidence persistence and registry admission

Base 69a71618be59e4fae8aa242ff26f556759682686. TESTED_LOCAL_PARTIAL; fleet 111 agents + 33 swarms, evidence pipeline. No agent execution or production acceptance.

Atomic snapshot replacement using a same-directory private temporary file, file fsync before replace, and directory fsync on POSIX. Pre-publication failure preserves existing destination; post-publication directory sync failure reports uncertainty, not rollback. Strict UTF-8 JSON registry input with duplicate-key, non-finite constant and float overflow rejection, object shape, 4 MiB input/output bound. The existing validation runs before publication.

Evidence: Linux, Python 3.13.5; original full module Git blob add45e16d35d269aacab5ed5e8e75da850f6de9e; tested module e85745aa844c043a8a357cfa406d39cd2c027e57; test blob 393fef4195dc075e09e1b696a4c3a8a98b9d0730.
- python3 -m unittest discover -s scripts/tests -p test_fleet_evidence_persistence.py -v: RED exit 1, six methods, nine failure reports including subtests; log SHA-256 883decd058f217e57b73cf375aed194ad4589d104dc0c571486f95ae611fb719.
- Same command GREEN 6/6 exit 0; log SHA-256 a20bc74ba8ca4b2f1bdf8c1b0abf61d8da437621c8e79e84d93d36b2895fd861.
- python3 -O -m unittest discover -s scripts/tests -p test_fleet_evidence_persistence.py -v: 6/6 exit 0; log SHA-256 637a803853f1be6493ddaaac2cc604db4ae6a6d387e6f937e59020b7d07ec65e.
- python3 -m py_compile scripts/evidence_pipeline.py scripts/tests/test_fleet_evidence_persistence.py: exit 0.

Real temporary filesystem, fixture registries, injected replace and fsync errors, real open-reader inode test. Git commit lookup controlled by fixture. No real power-loss test; newly created ancestor directory durability not guaranteed; concurrent writers last-writer-wins; non-POSIX directory fsync not tested. Temporary files can remain after abrupt process termination. Trusted output directory assumed. Full regression, actual registry execution, cryptographic authenticity, agents' runtime and Rust builds not verified in this session. No status uplift. Local checkout unavailable (DNS); full source module reconstructed and hash verified. Logs retained in session, not committed.
