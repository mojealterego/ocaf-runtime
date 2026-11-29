"""Regression tests for cooperative writer exclusion and snapshot fencing."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import evidence_pipeline as ep


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux directory flock contract')
class FleetEvidenceConcurrencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / 'evidence.json'
        self.out.write_bytes(b'previous snapshot')
        groups, members = ep._canonical_topology()
        agents = self.root / 'agents.json'
        swarms = self.root / 'swarms.json'
        agents.write_text(json.dumps({'agents': [
            {'agent_id': aid, 'group_id': group} for aid, group in groups.items()
        ]}), encoding='utf-8')
        swarms.write_text(json.dumps({'swarms': [
            {'swarm_id': sid, 'members': sorted(ids)} for sid, ids in members.items()
        ]}), encoding='utf-8')
        for p in (patch.object(ep, 'AGENTS', agents), patch.object(ep, 'SWARMS', swarms),
                  patch.object(ep, 'git_commit', return_value=('a' * 40, None))):
            p.start()
            self.addCleanup(p.stop)

    def test_busy_writer_process_rejected_then_recovery(self):
        code = ('import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY); '
                'fcntl.flock(fd,fcntl.LOCK_EX); print("locked",flush=True); sys.stdin.readline()')
        with subprocess.Popen([sys.executable, '-c', code, str(self.root)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), 'locked')
                with self.assertRaises(OSError):
                    ep.collect(self.out)
                self.assertEqual(self.out.read_bytes(), b'previous snapshot')
            finally:
                child.stdin.close()
                child.wait(timeout=5)
        self.assertEqual(ep.validate(ep.collect(self.out)), [])

    def test_changed_snapshot_is_not_overwritten(self):
        original = ep.load_registry
        def load(path):
            self.out.write_bytes(b'newer snapshot')
            return original(path)
        with patch.object(ep, 'load_registry', side_effect=load):
            with self.assertRaises(ValueError):
                ep.collect(self.out)
        self.assertEqual(self.out.read_bytes(), b'newer snapshot')
        self.assertEqual(ep.validate(ep.collect(self.out)), [])

    def test_new_destination_appearing_is_not_overwritten(self):
        self.out.unlink()
        original = ep.load_registry
        def load(path):
            self.out.write_bytes(b'new snapshot')
            return original(path)
        with patch.object(ep, 'load_registry', side_effect=load):
            with self.assertRaises(ValueError):
                ep.collect(self.out)
        self.assertEqual(self.out.read_bytes(), b'new snapshot')

    def test_symlink_destination_rejected(self):
        self.out.unlink()
        target = self.root / 'target.json'
        target.write_bytes(b'untouched')
        self.out.symlink_to(target)
        with self.assertRaises(OSError):
            ep.collect(self.out)
        self.assertTrue(self.out.is_symlink())
        self.assertEqual(target.read_bytes(), b'untouched')

    def test_fifo_destination_rejected(self):
        self.out.unlink()
        os.mkfifo(self.out)
        with self.assertRaises((OSError, ValueError)):
            ep.collect(self.out)
        self.assertTrue(self.out.is_fifo())

    def test_new_directory_and_destination_succeed(self):
        dest = self.root / 'new' / 'evidence.json'
        record = ep.collect(dest)
        self.assertEqual(ep.read_evidence(dest), record)
        self.assertEqual(ep.validate(record), [])
