"""Transactional checkpoint guard with real signed receipts and SQLite."""
import concurrent.futures
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_checkpoint as checkpoints
import fleet_evidence_receipts as receipts


class CheckpointGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'ledger.db'
        self.checkpoint = self.root / 'anchor.json'
        self.key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.policy = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                       'keys': {'verifier': self.key.public_key().public_bytes_raw().hex()}}
        self.trust = receipts._policy(self.policy)
        self.files = {k: self.root / k for k in ('artifact', 'build_log', 'test_log')}
        self.payload = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111', 'signer': 'verifier',
                        'component': 'OCAF-AGENT-001', 'source_commit': 'a' * 40,
                        'build_result': 'PASS', 'test_result': 'PASS', 'issued_at': 1000, 'expires_at': 1100}
        for k, path in self.files.items():
            path.write_bytes(k.encode())
            self.payload[k + '_digest'] = 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
        receipts.initialize(self.db, self.policy)
        self.admit('01' * 16)
        self.anchor = (self.checkpoint, checkpoints.create_checkpoint(self.db, self.checkpoint, self.trust)['checkpoint_sha256'])

    def envelope(self, rid, **changes):
        p = dict(self.payload, receipt_id=rid, **changes)
        raw = b'OCAF-FLEET-RECEIPT-V1\0' + json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        return {'payload': p, 'signature': self.key.sign(raw).hex()}

    def admit(self, rid, **kwargs):
        return receipts.admit(self.db, self.policy, self.envelope(rid), component='OCAF-AGENT-001',
                              source_commit='a' * 40, now=1050, **kwargs)

    def sql(self, sql):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(sql)

    def ids(self):
        with closing(sqlite3.connect(self.db)) as db:
            return [r[0] for r in db.execute('SELECT id FROM receipts ORDER BY id')]

    def test_guard_allows_append_and_preserves_old_anchor(self):
        result = self.admit('02' * 16, anchor=self.anchor)
        self.assertEqual(result['checkpoint_status'], 'PASS_CHECKPOINT_EXTENSION_ONLY')
        self.assertEqual(checkpoints.verify_checkpoint(self.db, *self.anchor, self.trust)['new_receipts'], 1)

    def test_rollback_rejects_admission_without_consuming_new_id(self):
        self.sql('DELETE FROM receipts')
        with self.assertRaisesRegex(ValueError, 'rollback'):
            self.admit('02' * 16, anchor=self.anchor)
        self.assertEqual(self.ids(), [])

    def test_mutated_anchor_rejected(self):
        self.checkpoint.chmod(0o600)
        self.checkpoint.write_bytes(self.checkpoint.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.admit('02' * 16, anchor=self.anchor)
        self.assertEqual(self.ids(), ['01' * 16])

    def test_wrong_trust_anchor_rejects_without_insertion(self):
        wrong = (self.anchor[0], 'sha256:' + '0' * 64)
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.admit('02' * 16, anchor=wrong)
        self.assertEqual(self.ids(), ['01' * 16])
        self.assertEqual(checkpoints.verify_checkpoint(self.db, *self.anchor, self.trust)['new_receipts'], 0)

    def test_checkpoint_symlink_is_rejected_without_insertion(self):
        link = self.root / 'anchor-link.json'
        link.symlink_to(self.checkpoint)
        with self.assertRaises(OSError):
            self.admit('02' * 16, anchor=(link, self.anchor[1]))
        self.assertEqual(self.ids(), ['01' * 16])

    def test_checkpoint_export_does_not_replace_existing_file(self):
        existing = self.root / 'existing.json'
        existing.write_bytes(b'preserve-existing-checkpoint')
        with self.assertRaises(FileExistsError):
            checkpoints.create_checkpoint(self.db, existing, self.trust)
        self.assertEqual(existing.read_bytes(), b'preserve-existing-checkpoint')

    def test_byte_admission_uses_same_guard(self):
        self.sql('UPDATE receipts SET admitted_at=1051')
        with self.assertRaisesRegex(ValueError, 'rollback'):
            receipts.admit_files(self.db, self.policy, self.envelope('02' * 16), component='OCAF-AGENT-001',
                                 source_commit='a' * 40, clock=lambda: 1050, anchor=self.anchor, **self.files)
        self.assertEqual(self.ids(), ['01' * 16])

    def test_guard_observes_rollback_committed_by_competing_writer(self):
        waiting = threading.Event()
        held = sqlite3.connect(self.db)
        self.addCleanup(held.close)
        held.execute('BEGIN IMMEDIATE')
        held.execute('DELETE FROM receipts')
        original = receipts._connect
        def traced(path):
            db = original(path)
            db.set_trace_callback(lambda sql: waiting.set() if sql == 'BEGIN IMMEDIATE' else None)
            return db
        with patch.object(receipts, '_connect', side_effect=traced), concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.admit, '02' * 16, anchor=self.anchor)
            try:
                self.assertTrue(waiting.wait(3))
            finally:
                held.commit()
            with self.assertRaisesRegex(ValueError, 'rollback'):
                future.result(timeout=6)
        self.assertEqual(self.ids(), [])

    def test_post_insert_guard_rolls_back_trigger_mutation(self):
        self.sql("CREATE TRIGGER mutate_history AFTER INSERT ON receipts BEGIN UPDATE receipts SET admitted_at=1051 WHERE id<>NEW.id; END")
        with self.assertRaisesRegex(ValueError, 'rollback'):
            self.admit('02' * 16, anchor=self.anchor)
        self.assertEqual(self.ids(), ['01' * 16])
        self.assertEqual(checkpoints.verify_checkpoint(self.db, *self.anchor, self.trust)['new_receipts'], 0)

    def test_successor_is_verified_extension_and_never_overwrites(self):
        self.admit('02' * 16, anchor=self.anchor)
        output = self.root / 'successor.json'
        old = self.checkpoint.read_bytes()
        result = checkpoints.advance_checkpoint(self.db, *self.anchor, output, self.trust)
        self.assertEqual(result['status'], 'CHECKPOINT_ADVANCED')
        self.assertEqual(result['receipts'], 2)
        self.assertEqual(self.checkpoint.read_bytes(), old)
        with self.assertRaises(FileExistsError):
            checkpoints.advance_checkpoint(self.db, *self.anchor, output, self.trust)
        self.sql("DELETE FROM receipts WHERE id='" + '01' * 16 + "'")
        with self.assertRaisesRegex(ValueError, 'rollback'):
            checkpoints.advance_checkpoint(self.db, *self.anchor, self.root / 'bad.json', self.trust)
        self.assertFalse((self.root / 'bad.json').exists())

    def test_cli_requires_both_anchor_arguments_and_rejects_rollback(self):
        policy_path, receipt_path = self.root / 'policy.json', self.root / 'receipt.json'
        policy_path.write_text(json.dumps(self.policy))
        now = int(time.time())
        receipt_path.write_text(json.dumps(self.envelope('02' * 16, issued_at=now-1, expires_at=now+120)))
        cmd = [sys.executable, receipts.__file__, 'admit', '--db', str(self.db), '--policy', str(policy_path),
               '--receipt', str(receipt_path), '--component', 'OCAF-AGENT-001', '--source-commit', 'a' * 40]
        partial = subprocess.run(cmd + ['--checkpoint', str(self.checkpoint)], capture_output=True, text=True, timeout=10)
        self.assertEqual(partial.returncode, 1, partial.stderr)
        args = ['--checkpoint', str(self.checkpoint), '--checkpoint-sha256', self.anchor[1]]
        self.sql('DELETE FROM receipts')
        bad = subprocess.run(cmd + args, capture_output=True, text=True, timeout=10)
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertIn('rollback', bad.stderr)
        self.assertEqual(self.ids(), [])

    def test_advance_cli(self):
        output = self.root / 'new.json'
        cmd = [sys.executable, checkpoints.__file__, 'advance', '--db', str(self.db), '--checkpoint', str(output),
               '--previous-checkpoint', str(self.checkpoint), '--expected', self.anchor[1], '--trust-fingerprint', self.trust]
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['status'], 'CHECKPOINT_ADVANCED')
        self.assertTrue(output.exists())


if __name__ == '__main__':
    unittest.main()
