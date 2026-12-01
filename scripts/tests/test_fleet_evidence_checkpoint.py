import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_checkpoint as gate


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / 'ledger.db'
        self.checkpoint = self.root / 'anchor.json'
        self.trust = 'a' * 64
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE trust (id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL)')
            db.execute('INSERT INTO trust VALUES (1, ?)', (self.trust,))
            db.execute('CREATE TABLE receipts (id TEXT PRIMARY KEY, envelope BLOB NOT NULL, admitted_at INTEGER NOT NULL)')
            db.execute('CREATE TABLE verified_files (id TEXT PRIMARY KEY, artifact_bytes INTEGER, build_log_bytes INTEGER, test_log_bytes INTEGER)')
            db.execute('CREATE TABLE retained_files (id TEXT PRIMARY KEY, store_path TEXT)')
        self.add('01' * 16)

    def sql(self, command, args=()):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(command, args)

    def add(self, rid):
        self.sql('INSERT INTO receipts VALUES (?, ?, ?)', (rid, b'{"fixture":true}', 1050))
        self.sql('INSERT INTO verified_files VALUES (?,1,2,3)', (rid,))
        self.sql('INSERT INTO retained_files VALUES (?,?)', (rid, '/trusted/cas'))

    def anchor(self):
        return gate.create_checkpoint(self.db, self.checkpoint, self.trust)['checkpoint_sha256']

    def verify(self, anchor, **kwargs):
        return gate.verify_checkpoint(self.db, self.checkpoint, anchor, self.trust, **kwargs)

    def test_append_only_growth_and_read_only(self):
        anchor = self.anchor()
        self.add('02' * 16)
        before = self.db.read_bytes()
        result = self.verify(anchor)
        self.assertEqual(result['status'], 'PASS_CHECKPOINT_EXTENSION_ONLY')
        self.assertEqual(result['new_receipts'], 1)
        self.assertEqual(self.db.read_bytes(), before)

    def test_old_database_rollback(self):
        before = self.db.read_bytes()
        self.add('02' * 16)
        anchor = self.anchor()
        self.db.write_bytes(before)
        with self.assertRaises(ValueError):
            self.verify(anchor)

    def test_metadata_deletion_or_mutation(self):
        anchor = self.anchor()
        self.sql('UPDATE verified_files SET artifact_bytes=9')
        with self.assertRaises(ValueError):
            self.verify(anchor)
        self.sql('UPDATE verified_files SET artifact_bytes=1')
        self.sql('DELETE FROM retained_files')
        with self.assertRaises(ValueError):
            self.verify(anchor)

    def test_receipt_mutation(self):
        anchor = self.anchor()
        self.sql('UPDATE receipts SET admitted_at=1051')
        with self.assertRaises(ValueError):
            self.verify(anchor)

    def test_anchor_tampering_and_wrong_digest(self):
        anchor = self.anchor()
        with self.assertRaises(ValueError):
            self.verify('sha256:' + '0' * 64)
        raw = self.checkpoint.read_bytes()
        self.checkpoint.write_bytes(raw + b' ')
        with self.assertRaises(ValueError):
            self.verify(anchor)

    def test_create_no_overwrite_and_deterministic(self):
        anchor = self.anchor()
        with self.assertRaises(FileExistsError):
            self.anchor()
        second = self.root / 'second.json'
        self.assertEqual(gate.create_checkpoint(self.db, second, self.trust)['checkpoint_sha256'], anchor)
        self.assertEqual(self.checkpoint.read_bytes(), second.read_bytes())

    def test_orphan_and_limits_fail_closed(self):
        anchor = self.anchor()
        self.add('02' * 16)
        with self.assertRaises(ValueError):
            self.verify(anchor, max_rows=1)
        self.sql('DELETE FROM receipts WHERE id=?', ('02' * 16,))
        with self.assertRaises(ValueError):
            self.verify(anchor)

    def test_trust_binding_and_symlink(self):
        anchor = self.anchor()
        with self.assertRaises(ValueError):
            gate.verify_checkpoint(self.db, self.checkpoint, anchor, 'b' * 64)
        alias = self.root / 'alias'
        alias.symlink_to(self.checkpoint)
        with self.assertRaises(OSError):
            gate.verify_checkpoint(self.db, alias, anchor, self.trust)

    def test_cli_and_exact_snapshot(self):
        anchor = self.anchor()
        cmd = [sys.executable, gate.__file__, 'verify', '--db', str(self.db), '--checkpoint', str(self.checkpoint), '--trust-fingerprint', self.trust, '--expected', anchor]
        good = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout)['new_receipts'], 0)
        self.sql('DELETE FROM retained_files')
        bad = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn('Traceback', bad.stderr)


if __name__ == '__main__':
    unittest.main()
