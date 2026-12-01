"""Read-only retained CAS audit using actual admissions, SQLite and Ed25519."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_receipts as receipts
import fleet_evidence_cas_audit as audit


class CasAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'ledger.db'
        self.cas = self.root / 'cas'
        self.cas.mkdir()
        self.key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.policy = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                       'keys': {'verifier': self.key.public_key().public_bytes_raw().hex()}}
        self.files = {k: self.root / k for k in ('artifact', 'build_log', 'test_log')}
        self.payload = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                        'signer': 'verifier', 'receipt_id': '01' * 16,
                        'component': 'OCAF-AGENT-001', 'source_commit': 'a' * 40,
                        'build_result': 'PASS', 'test_result': 'PASS',
                        'issued_at': 1000, 'expires_at': 1100}
        for k, path in self.files.items():
            path.write_bytes(k.encode())
            self.payload[k + '_digest'] = 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
        receipts.initialize(self.db, self.policy)

    def envelope(self, **changes):
        p = dict(self.payload, **changes)
        raw = b'OCAF-FLEET-RECEIPT-V1\0' + json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        return {'payload': p, 'signature': self.key.sign(raw).hex()}

    def admit(self, **changes):
        receipts.admit_files(self.db, self.policy, self.envelope(**changes),
                             component='OCAF-AGENT-001', source_commit='a' * 40,
                             clock=lambda: 1050, cas_dir=self.cas, **self.files)

    def run_audit(self, **kwargs):
        return audit.audit(self.db, self.policy, self.cas, **kwargs)

    def obj(self, field):
        return self.cas / self.payload[field + '_digest'].replace(':', '-')

    def sql(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(sql, params)

    def test_historical_receipts_dedup_and_read_only(self):
        self.admit()
        self.admit(receipt_id='02' * 16)
        (self.cas / ('sha256-' + '0' * 64)).write_bytes(b'unreferenced')
        before = self.db.read_bytes()
        result = self.run_audit()
        self.assertEqual(result['status'], 'PASS_CAS_INTEGRITY_ONLY')
        self.assertEqual(result['retained_receipts'], 2)
        self.assertEqual(result['verified_objects'], 3)
        self.assertEqual(result['unreferenced_candidates'], 1)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(len(list(self.cas.iterdir())), 4)

    def test_missing_corrupt_and_symlink_object(self):
        self.admit()
        obj = self.obj('artifact')
        raw = obj.read_bytes()
        obj.unlink()
        with self.assertRaises((OSError, ValueError)):
            self.run_audit()
        obj.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            self.run_audit()
        obj.unlink()
        self.files['artifact'].write_bytes(raw)
        obj.symlink_to(self.files['artifact'])
        with self.assertRaises(OSError):
            self.run_audit()
        self.assertTrue(obj.is_symlink())

    def test_corrupt_signature_and_timestamp(self):
        self.admit()
        env = self.envelope()
        env['signature'] = '00' * 64
        raw = json.dumps(env, sort_keys=True, separators=(',', ':')).encode('ascii')
        self.sql('UPDATE receipts SET envelope=?', (raw,))
        with self.assertRaises(ValueError):
            self.run_audit()
        raw = json.dumps(self.envelope(), sort_keys=True, separators=(',', ':')).encode('ascii')
        self.sql('UPDATE receipts SET envelope=?, admitted_at=1100', (raw,))
        with self.assertRaises(ValueError):
            self.run_audit()

    def test_size_and_store_binding(self):
        self.admit()
        self.sql('UPDATE verified_files SET artifact_bytes=1')
        with self.assertRaises(ValueError):
            self.run_audit()
        self.sql('UPDATE verified_files SET artifact_bytes=?', (self.files['artifact'].stat().st_size,))
        self.sql('UPDATE retained_files SET store_path=?', ('/untrusted',))
        with self.assertRaises(ValueError):
            self.run_audit()

    def test_dangling_rows_rejected(self):
        self.admit()
        self.sql('DELETE FROM verified_files')
        with self.assertRaises(ValueError):
            self.run_audit()
        self.sql('DELETE FROM retained_files')
        self.sql('CREATE TABLE IF NOT EXISTS verified_files (id TEXT PRIMARY KEY, artifact_bytes INTEGER, build_log_bytes INTEGER, test_log_bytes INTEGER)')
        self.sql('INSERT INTO verified_files VALUES (?,1,1,1)', ('03' * 16,))
        with self.assertRaises(ValueError):
            self.run_audit()

    def test_empty_and_legacy_are_not_certified(self):
        self.assertEqual(self.run_audit()['status'], 'NO_RETAINED_EVIDENCE')
        receipts.admit(self.db, self.policy, self.envelope(), component='OCAF-AGENT-001',
                       source_commit='a' * 40, now=1050)
        result = self.run_audit()
        self.assertEqual(result['status'], 'NO_RETAINED_EVIDENCE')
        self.assertEqual(result['unretained_receipts'], 1)

    def test_policy_mismatch_and_symlink_directory(self):
        self.admit()
        with self.assertRaises(ValueError):
            audit.audit(self.db, dict(self.policy, tenant='other'), self.cas)
        alias = self.root / 'alias'
        alias.symlink_to(self.cas, target_is_directory=True)
        with self.assertRaises(OSError):
            audit.audit(self.db, self.policy, alias)

    def test_limits_fail_closed(self):
        self.admit()
        self.admit(receipt_id='02' * 16)
        for limits in ({'max_receipts': 1}, {'max_bytes': 1}, {'max_entries': 1}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                self.run_audit(**limits)

    def test_cli_exit_codes(self):
        policy_path = self.root / 'policy.json'
        policy_path.write_text(json.dumps(self.policy))
        cmd = [sys.executable, audit.__file__, '--db', str(self.db), '--policy', str(policy_path), '--cas-dir', str(self.cas)]
        empty = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(empty.returncode, 1, empty.stderr)
        self.assertEqual(json.loads(empty.stdout)['status'], 'NO_RETAINED_EVIDENCE')
        self.admit()
        good = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout)['status'], 'PASS_CAS_INTEGRITY_ONLY')
        self.obj('artifact').unlink()
        bad = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn('Traceback', bad.stderr)


if __name__ == '__main__':
    unittest.main()
