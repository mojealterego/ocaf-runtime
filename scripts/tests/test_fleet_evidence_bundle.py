"""Signed receipt and actual bytes must pass before durable admission."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_receipts as gate


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'ledger.db'
        self.key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.policy = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                       'keys': {'verifier-a': self.key.public_key().public_bytes_raw().hex()}}
        self.paths = {k: self.root / k for k in ('artifact', 'build_log', 'test_log')}
        for k, path in self.paths.items():
            path.write_bytes(k.encode('ascii') + b'\n')
        self.payload = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                        'signer': 'verifier-a', 'receipt_id': '03' * 16,
                        'component': 'OCAF-AGENT-001', 'source_commit': 'a' * 40,
                        'build_result': 'PASS', 'test_result': 'PASS',
                        'issued_at': 1000, 'expires_at': 1100}
        for k, path in self.paths.items():
            self.payload[k + '_digest'] = 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
        gate.initialize(self.db, self.policy)

    def envelope(self):
        p = dict(self.payload)
        raw = b'OCAF-FLEET-RECEIPT-V1\0' + json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        return {'payload': p, 'signature': self.key.sign(raw).hex()}

    def admit(self, envelope=None, clock=lambda: 1050):
        return gate.admit_files(self.db, self.policy, self.envelope() if envelope is None else envelope,
                                component='OCAF-AGENT-001', source_commit='a' * 40,
                                clock=clock, **self.paths)

    def count(self):
        with sqlite3.connect(self.db) as db:
            return db.execute('SELECT count(*) FROM receipts').fetchone()[0]

    def test_verified_bytes_are_committed_with_receipt(self):
        result = self.admit()
        self.assertEqual(result['status'], 'PASS_SIGNED_RECEIPT_AND_BYTES_ONLY')
        sizes = tuple(p.stat().st_size for p in self.paths.values())
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT artifact_bytes, build_log_bytes, test_log_bytes FROM verified_files').fetchone(), sizes)
        self.assertEqual(self.count(), 1)
        with self.assertRaises(ValueError):
            self.admit()

    def test_any_mismatch_does_not_consume_receipt(self):
        for path in self.paths.values():
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                path.write_bytes(b'tampered')
                with self.assertRaises(ValueError):
                    self.admit()
                self.assertEqual(self.count(), 0)
                path.write_bytes(raw)
        self.admit()

    def test_missing_file_and_symlink_do_not_consume(self):
        path = self.paths['test_log']
        raw = path.read_bytes()
        path.unlink()
        with self.assertRaises(OSError):
            self.admit()
        other = self.root / 'other'
        other.write_bytes(raw)
        path.symlink_to(other)
        with self.assertRaises(OSError):
            self.admit()
        self.assertEqual(self.count(), 0)
        path.unlink()
        path.write_bytes(raw)
        self.admit()

    def test_invalid_signature_precedes_file_access(self):
        envelope = self.envelope()
        envelope['signature'] = '00' * 64
        self.paths['artifact'].unlink()
        with self.assertRaisesRegex(ValueError, 'signature'):
            self.admit(envelope)
        self.assertEqual(self.count(), 0)

    def test_expired_during_hashing_does_not_consume(self):
        times = iter((1050, 1100))
        with self.assertRaisesRegex(ValueError, 'time window'):
            self.admit(clock=lambda: next(times))
        self.assertEqual(self.count(), 0)
        self.admit()

    def test_legacy_receipt_cannot_be_upgraded_via_replay(self):
        gate.admit(self.db, self.policy, self.envelope(), component='OCAF-AGENT-001', source_commit='a' * 40, now=1050)
        with self.assertRaises(ValueError):
            self.admit()
        self.assertEqual(self.count(), 1)

    def test_verified_files_insert_failure_rolls_back_receipt(self):
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE verified_files (unrelated TEXT)')
        with self.assertRaises(ValueError):
            self.admit()
        self.assertEqual(self.count(), 0)

    def test_cli_real_files(self):
        now = int(time.time())
        self.payload.update(issued_at=now-1, expires_at=now+60)
        policy, receipt = self.root / 'policy.json', self.root / 'receipt.json'
        policy.write_text(json.dumps(self.policy))
        receipt.write_text(json.dumps(self.envelope()))
        cmd = [sys.executable, gate.__file__, 'admit-files', '--db', str(self.db), '--policy', str(policy), '--receipt', str(receipt), '--component', 'OCAF-AGENT-001', '--source-commit', 'a'*40, '--artifact', str(self.paths['artifact']), '--build-log', str(self.paths['build_log']), '--test-log', str(self.paths['test_log'])]
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['status'], 'PASS_SIGNED_RECEIPT_AND_BYTES_ONLY')
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1)
        self.assertNotIn('Traceback', run.stderr)


if __name__ == '__main__':
    unittest.main()
