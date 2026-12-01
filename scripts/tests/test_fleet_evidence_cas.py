"""CAS retention and signed receipt admission on a real local filesystem."""
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_storage as storage
import fleet_evidence_receipts as gate


class CasTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cas = self.root / 'cas'
        self.cas.mkdir()
        self.source = self.root / 'artifact'
        self.source.write_bytes(b'abc' * 400000)
        self.expected = 'sha256:' + hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.dest = self.cas / self.expected.replace(':', '-')

    def test_exact_bytes_and_idempotence(self):
        size = storage.archive_artifact(self.source, self.cas, self.expected)
        self.assertEqual(size, self.source.stat().st_size)
        self.assertEqual(self.dest.read_bytes(), self.source.read_bytes())
        inode = self.dest.stat().st_ino
        self.assertEqual(storage.archive_artifact(self.source, self.cas, self.expected), size)
        self.assertEqual(self.dest.stat().st_ino, inode)
        self.assertEqual(list(self.cas.iterdir()), [self.dest])
        self.source.unlink()
        self.assertEqual(storage.verify_artifact(self.dest, self.expected), size)

    def test_wrong_digest_and_limit_leave_no_object(self):
        for expected, limit in (('sha256:' + '0' * 64, 2000000), (self.expected, 10)):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                storage.archive_artifact(self.source, self.cas, expected, max_bytes=limit)
            self.assertEqual(list(self.cas.iterdir()), [])

    def test_corrupt_existing_object_is_not_replaced(self):
        self.dest.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            storage.archive_artifact(self.source, self.cas, self.expected)
        self.assertEqual(self.dest.read_bytes(), b'corrupt')
        self.assertEqual(list(self.cas.iterdir()), [self.dest])

    def test_symlink_and_fifo_rejected(self):
        self.dest.symlink_to(self.source)
        with self.assertRaises(OSError):
            storage.archive_artifact(self.source, self.cas, self.expected)
        self.dest.unlink()
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            storage.archive_artifact(fifo, self.cas, self.expected)
        self.assertEqual(list(self.cas.iterdir()), [])

    def test_publication_failure_cleans_temp(self):
        with patch('os.link', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                storage.archive_artifact(self.source, self.cas, self.expected)
        self.assertEqual(list(self.cas.iterdir()), [])

    def test_signed_bundle_retained_before_admission(self):
        from test_fleet_evidence_deadline import DeadlineTests
        fixture = DeadlineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        result = gate.admit_files(fixture.db, fixture.policy, fixture.envelope,
                                  component='OCAF-AGENT-001', source_commit='a' * 40,
                                  clock=lambda: 1050, cas_dir=self.cas, **fixture.files)
        self.assertEqual(result['status'], 'PASS_SIGNED_RECEIPT_AND_CAS_ONLY')
        with sqlite3.connect(fixture.db) as db:
            self.assertEqual(db.execute('SELECT id FROM retained_files').fetchall(), [('01' * 16,)])
        for key, path in fixture.files.items():
            digest = fixture.envelope['payload'][key + '_digest']
            obj = self.cas / digest.replace(':', '-')
            self.assertEqual(obj.read_bytes(), path.read_bytes())

    def test_failed_bundle_does_not_consume_receipt(self):
        from test_fleet_evidence_deadline import DeadlineTests
        fixture = DeadlineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        path = fixture.files['test_log']
        raw = path.read_bytes()
        path.write_bytes(b'bad')
        kwargs = dict(component='OCAF-AGENT-001', source_commit='a' * 40,
                      clock=lambda: 1050, cas_dir=self.cas, **fixture.files)
        with self.assertRaises(ValueError):
            gate.admit_files(fixture.db, fixture.policy, fixture.envelope, **kwargs)
        self.assertEqual(fixture.rows(), [])
        path.write_bytes(raw)
        gate.admit_files(fixture.db, fixture.policy, fixture.envelope, **kwargs)
        self.assertEqual(fixture.rows(), [(1050,)])


if __name__ == '__main__':
    unittest.main()
