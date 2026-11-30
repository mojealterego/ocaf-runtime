# OMEGA-X research report consistency — engineering evidence

Source revision: mojealterego/Omega-X-Evolution-@e33df08418ff3ccdd71c85c0c71a57d04dfb4202, meta.py and engine.py. OCAF native patch: 6ffb36aa4d38bda79cb10c5b2104c288e2014b24.

Executed locally: Python 3.13, pytest, `python -m pytest -q /mnt/data/ocaf_evolution_contract_check/test_reference.py`. Output: `4 passed in 0.33s`. Reproduce from repository root with `python -m pytest -q tests/engineering/omega_x/test_reference.py`.

Coverage of model: 20,000 seeded ranking comparisons, 20,000 seeded promotion comparisons, 25 single-operator lexical cases, explicit missing-holdout rejection. The Python test models the Rust ordering; it does not import, compile, run or prove the Rust adapter, and does not execute the upstream evolution engine. It is an engineering consistency check on a restricted metric domain. Upstream arithmetic benchmark results are not agent-capability evidence. The Rust suite contains 16 source tests; RED/GREEN and native execution are unverified. Earlier CI jobs had empty steps and log retrieval returned BlobNotFound (404). No new paid runner or cloud service was launched. Stage 1 OPEN; release DENY.
