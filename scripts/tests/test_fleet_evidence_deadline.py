"""Receipt clock must be checked inside the SQLite writer transaction."""
import concurrent.futures
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_receipts as gate


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'ledger.db'
        key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.policy = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                       'keys': {'verifier': key.public_key().public_bytes_raw().hex()}}
        self.files = {k: self.root / k for k in ('artifact', 'build_log', 'test_log')}
        p = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111', 'signer': 'verifier',
             'receipt_id': '01' * 16, 'component': 'OCAF-AGENT-001', 'source_commit': 'a' * 40,
             'build_result': 'PASS', 'test_result': 'PASS', 'issued_at': 1000, 'expires_at': 1100}
        for k, path in self.files.items():
            path.write_bytes(k.encode())
            p[k + '_digest'] = 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
        self.envelope = {'payload': p, 'signature': key.sign(b'OCAF-FLEET-RECEIPT-V1\0' +
                         json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')).hex()}
        gate.initialize(self.db, self.policy)

    def admit(self, clock):
        return gate.admit_files(self.db, self.policy, self.envelope, component='OCAF-AGENT-001',
                                source_commit='a' * 40, clock=clock, **self.files)

    def rows(self):
        with sqlite3.connect(self.db) as db:
            return db.execute('SELECT admitted_at FROM receipts').fetchall()

    def test_expired_after_writer_lock_is_not_consumed(self):
        waiting = threading.Event()
        held = sqlite3.connect(self.db)
        self.addCleanup(held.close)
        held.execute('BEGIN IMMEDIATE')
        original = gate._connect
        def traced(path):
            db = original(path)
            db.set_trace_callback(lambda sql: waiting.set() if sql == 'BEGIN IMMEDIATE' else None)
            return db
        times = iter((1050, 1050, 1100))
        with patch.object(gate, '_connect', side_effect=traced), concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.admit, lambda: next(times))
            try:
                self.assertTrue(waiting.wait(3))
            finally:
                held.rollback()
            with self.assertRaisesRegex(ValueError, 'time window'):
                future.result(timeout=6)
        self.assertEqual(self.rows(), [])
        self.admit(lambda: 1050)
        self.assertEqual(self.rows(), [(1050,)])

    def test_timestamp_reflects_transaction_admission(self):
        times = iter((1050, 1051, 1052))
        self.admit(lambda: next(times))
        self.assertEqual(self.rows(), [(1052,)])

    def test_regressing_or_invalid_clock_after_lock(self):
        for value in (1050, True, 1052.0, 1100):
            with self.subTest(value=value):
                times = iter((1050, 1051, value))
                with self.assertRaisesRegex(ValueError, 'time window'):
                    self.admit(lambda: next(times))
                self.assertEqual(self.rows(), [])

    def test_signature_only_live_clock_is_checked_inside_transaction(self):
        with self.assertRaisesRegex(ValueError, 'time window'):
            gate.admit(self.db, self.policy, self.envelope, component='OCAF-AGENT-001',
                       source_commit='a' * 40, now=1050, clock=lambda: 1100)
        self.assertEqual(self.rows(), [])
        result = gate.admit(self.db, self.policy, self.envelope, component='OCAF-AGENT-001',
                            source_commit='a' * 40, now=1050, clock=lambda: 1051)
        self.assertEqual(result['status'], 'PASS_SIGNED_RECEIPT_ONLY')
        self.assertEqual(self.rows(), [(1051,)])

    def test_fixed_clock_legacy_api_remains_compatible(self):
        gate.admit(self.db, self.policy, self.envelope, component='OCAF-AGENT-001',
                   source_commit='a' * 40, now=1050)
        self.assertEqual(self.rows(), [(1050,)])
        with self.assertRaises(ValueError):
            gate.admit(self.db, self.policy, self.envelope, component='OCAF-AGENT-001',
                       source_commit='a' * 40, now=1050)


if __name__ == '__main__':
    unittest.main()
