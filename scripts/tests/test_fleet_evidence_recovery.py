import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_recovery as recovery


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cas = self.root / 'cas'
        self.cas.mkdir()
        self.backup = self.root / 'backup'
        self.raw = b'abc' * 400000
        self.backup.write_bytes(self.raw)
        self.digest = 'sha256:' + hashlib.sha256(self.raw).hexdigest()
        self.dest = self.cas / self.digest.replace(':', '-')

    def recover(self, **kw):
        return recovery.recover_object(self.cas, self.backup, self.digest, **kw)

    def test_missing_object_restored_and_idempotent(self):
        self.assertEqual(self.recover()['status'], 'RESTORED_MISSING')
        self.assertEqual(self.dest.read_bytes(), self.raw)
        inode = self.dest.stat().st_ino
        self.backup.unlink()
        self.assertEqual(self.recover()['status'], 'ALREADY_VALID')
        self.assertEqual(self.dest.stat().st_ino, inode)
        self.assertEqual(list(self.cas.iterdir()), [self.dest])

    def test_corruption_requires_explicit_repair(self):
        self.dest.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.dest.read_bytes(), b'corrupt')
        self.assertEqual(list(self.cas.iterdir()), [self.dest])

    def test_repair_preserves_corrupted_inode(self):
        self.dest.write_bytes(b'corrupt')
        inode = self.dest.stat().st_ino
        result = self.recover(repair_corrupt=True)
        self.assertEqual(result['status'], 'RESTORED_CORRUPT')
        quarantine = self.cas / result['quarantine']
        self.assertEqual(quarantine.read_bytes(), b'corrupt')
        self.assertEqual(quarantine.stat().st_ino, inode)
        self.assertEqual(self.dest.read_bytes(), self.raw)
        self.assertNotEqual(self.dest.stat().st_ino, inode)

    def test_bad_backup_preserves_original(self):
        self.dest.write_bytes(b'corrupt')
        self.backup.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            self.recover(repair_corrupt=True)
        self.assertEqual(self.dest.read_bytes(), b'corrupt')
        self.assertEqual(list(self.cas.iterdir()), [self.dest])

    def test_symlink_and_fifo_rejected(self):
        self.dest.symlink_to(self.backup)
        with self.assertRaises((OSError, ValueError)):
            self.recover(repair_corrupt=True)
        self.assertTrue(self.dest.is_symlink())
        self.dest.unlink()
        os.mkfifo(self.dest)
        with self.assertRaises((OSError, ValueError)):
            self.recover(repair_corrupt=True)
        self.assertTrue(self.dest.is_fifo())

    def test_replace_failure_preserves_canonical_and_quarantine(self):
        self.dest.write_bytes(b'corrupt')
        with patch('os.replace', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                self.recover(repair_corrupt=True)
        self.assertEqual(self.dest.read_bytes(), b'corrupt')
        entries = [p for p in self.cas.iterdir() if p != self.dest]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].name.startswith('.corrupt-'))
        self.assertEqual(entries[0].read_bytes(), b'corrupt')

    def test_limits_and_digest_validation(self):
        with self.assertRaises(ValueError):
            self.recover(max_bytes=10)
        with self.assertRaises(ValueError):
            recovery.recover_object(self.cas, self.backup, '../escape')
        self.assertEqual(list(self.cas.iterdir()), [])

    def test_concurrent_recovery_lock_rejected(self):
        import fcntl
        fd = os.open(self.cas, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(OSError):
                self.recover()
        finally:
            os.close(fd)
        self.assertEqual(list(self.cas.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
