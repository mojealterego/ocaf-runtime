# Fleet evidence topology and collector admission

Date: 2026-11-28. Base 948fb98ca91a574d8161bce3c41b28c5a01ba44c. TESTED_LOCAL (focused complete Python module). No agent or swarm acceptance or deployment approval.

Validate the existing fleet v1 topology: G01-G12 contain four sequential agent IDs each, G13-G33 contain three. Agent group and swarm member set must match canonical membership, not merely each other. Reject missing/duplicate/foreign/malformed membership, allow order-independent valid rows. Validate collector output before writing, reject invalid registry topology without replacing previous evidence, handle common CLI collection exceptions with exit 1. This fixed v1 contract was checked against both live source registries (111 agents and 33 swarms); changes to topology require a coordinated contract revision.

Environment: Python 3.13.5, Linux. Complete original module Git blob 316ed0c08891c0b1e2c557833917ce6f3d67e690 reconstructed byte-for-byte. Patched blob add45e16d35d269aacab5ed5e8e75da850f6de9e. Original previous test blob a10b193294643e70430a8b0dee3fef1a18d9bd3f; updated fixture blob 4ffca593c2817365babeb72a3e77452bcb5aa8de. New test blob 7bbf8280130f8635d87db1adbb5311c072f8548b.

Commands and evidence:
- python3 -m unittest discover -s scripts/tests -p test_fleet_evidence_topology.py -v. RED 5 methods, 12 failure reports including subtests, exit 1. Log SHA-256 02552b5b6083d973acd5ce0d495e8c94c4cc816178ce9cfc40e6c8fd65ccf808.
- Same command GREEN 5/5 PASS, exit 0. Log SHA-256 cb27c6f20e7f5ee0400cecae7d807e843920d4f956e3e1805127ed05500375d0.
- python3 -O -m unittest discover -s scripts/tests -p 'test_*evidence*.py' -v. Local subset: exactly the previous evidence and new topology suites; 12/12 PASS, exit 0. Log SHA-256 0b5fad42bc941aa72074cc3e6110ead43db3e04216060e718a56dbd215079c2a.
- python3 -m py_compile scripts/evidence_pipeline.py scripts/tests/*.py (local two test files), exit 0.
- Both actual historical baseline documents reconstructed from source content, 87804 bytes each, exact Git blobs c09bb3412407337bd026ab99cb0c27d65cb4a088 and 9f4d1ede0804728f71c0e88aa3220c32e662db91. python3 -O scripts/evidence_pipeline.py validate --output <baseline>: PASS_STRUCTURE_ONLY for each, exit 0. Combined log SHA-256 cedd81b01e2ac209c8aebc9c6ce2f5684e546579a7ae6b34cf766dbe80fb1c11.

Collector tests use real temporary filesystem and fixture registries with controlled git commit result; no actual agent execution. Existing CI workflow extended; no manual dispatch. Raw logs provided in session, not committed.

Remaining: atomic replacement and crash durability of valid collected output, strict registry parsing, cryptographic receipt and artifact authenticity, actual agent runtime verification, full repository regression and Rust builds. Local GitHub DNS and Rust toolchain unavailable. Structural validation does not prove actual deployment. No external audit requirement.
