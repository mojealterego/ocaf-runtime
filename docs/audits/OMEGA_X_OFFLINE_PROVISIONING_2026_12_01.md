# OMEGA-X offline provisioning — increment 1.2 (2026-12-01)

The reviewed upstream Git tree pins all 179 Python modules under `omega_x_evolution/` plus LICENSE (180 blobs, 1401197 bytes). No source files are republished in this commit; the lock contains paths, sizes and Git blob identifiers. The local POSIX installer verifies each byte against the trusted lock before creating a new venv without pip. It copies only locked paths and records SHA-256 per file. The lock is trusted via the OCAF repository revision, not a signature, and Git SHA-1 is not PQC or a malicious-collision-resistant attestation. The destination parent and host interpreter must be trusted. A venv is dependency isolation, not an OS security sandbox. No automatic network access, package installation from indexes, release or fallback.

Local Python 3.13.5 test command: `python -m unittest discover -s tests -p test_provision_omega_x.py -v` (equivalent scoped discovery in isolated local test directory). 7 tests passed in 0.053s; fixture includes a real venv and subprocess, altered/missing source, symlink, FIFO, unsafe/duplicate lock entries, and preexisting destination. Tests were authored first; initial run failed at missing implementation import, not a behavioral RED. The actual upstream package was not installed or executed locally. CI remained failed at previous HEAD 81286c3ab263655471024abbf989c31e64214def; local Rust absent and network DNS unavailable. No paid cloud runner launched.

Usage with an authorized checkout of the exact source revision:

```sh
python scripts/provision_omega_x.py /path/to/omega-x-checkout /path/to/new-venv
/path/to/new-venv/bin/python -I -m omega_x_evolution.meta --rounds 1 --population 2 --generations 1 --seed 42
cargo test --locked --no-default-features --test omega_x_evolution
```

Run the engine only inside an appropriately restricted trusted host environment. The source lock covers the package, not all optional dependencies; offline CLI dependencies must still be verified. No verified Rust runtime, real OMEGA-X benchmark result, OM Engine dispatch or agent activation is claimed. Stage 1 remains OPEN.
