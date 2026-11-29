"""Real filesystem tests for the fleet snapshot and artifact byte boundary."""
import hashlib
import json
import subprocess
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_storage as storage
import evidence_pipeline as pipeline


class FleetEvidenceStorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'evidence.json'
        self.source.write_bytes(b'{"status":"PENDING_EVIDENCE"}\n')
        self.archive = self.root / 'archive'
        self.archive.mkdir()

    def test_archive_exact_bytes_and_idempotent_reuse(self):
        raw = self.source.read_bytes()
        expected = hashlib.sha256(raw).hexdigest()
        first = storage.archive_snapshot(self.source, self.archive, expected)
        self.assertEqual(first.name, f'sha256-{expected}.json')
        self.assertEqual(first.read_bytes(), raw)
        inode = first.stat().st_ino
        self.assertEqual(storage.archive_snapshot(self.source, self.archive, expected), first)
        self.assertEqual(first.stat().st_ino, inode)
        self.assertEqual(list(self.archive.iterdir()), [first])

    def test_changed_source_is_not_archived(self):
        with self.assertRaises(ValueError):
            storage.archive_snapshot(self.source, self.archive, '0' * 64)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_existing_archive_corruption_is_not_overwritten(self):
        expected = hashlib.sha256(self.source.read_bytes()).hexdigest()
        dest = self.archive / f'sha256-{expected}.json'
        dest.write_bytes(b'corrupted')
        with self.assertRaises(ValueError):
            storage.archive_snapshot(self.source, self.archive, expected)
        self.assertEqual(dest.read_bytes(), b'corrupted')
        self.assertEqual(list(self.archive.iterdir()), [dest])

    def test_archive_link_failure_cleans_temporary_file(self):
        with patch('os.link', side_effect=OSError('injected publication failure')):
            with self.assertRaises(OSError):
                storage.archive_snapshot(self.source, self.archive)
        self.assertEqual(list(self.archive.iterdir()), [])
        self.assertTrue(self.source.exists())

    def test_symlink_and_fifo_are_rejected(self):
        symlink = self.root / 'alias'
        symlink.symlink_to(self.source)
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        for path in (symlink, fifo):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                storage.archive_snapshot(path, self.archive)
        alias_dir = self.root / 'archive-alias'
        alias_dir.symlink_to(self.archive, target_is_directory=True)
        with self.assertRaises(OSError):
            storage.archive_snapshot(self.source, alias_dir)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_artifact_hash_checks_real_bytes_and_size(self):
        artifact = self.root / 'agent.wasm'
        artifact.write_bytes(b'\x00asm\x01\x00\x00\x00')
        expected = 'sha256:' + hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.assertEqual(storage.verify_artifact(artifact, expected, max_bytes=8), 8)
        with self.assertRaises(ValueError):
            storage.verify_artifact(artifact, expected, max_bytes=7)
        artifact.write_bytes(b'modified')
        with self.assertRaises(ValueError):
            storage.verify_artifact(artifact, expected)
        with self.assertRaises(ValueError):
            storage.verify_artifact(artifact, 'sha256:bad')

    def test_archive_snapshot_size_limit(self):
        with self.source.open('wb') as stream:
            stream.truncate(storage.MAX_SNAPSHOT_BYTES + 1)
        with self.assertRaises(ValueError):
            storage.archive_snapshot(self.source, self.archive)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_existing_symlink_archive_is_rejected(self):
        expected = hashlib.sha256(self.source.read_bytes()).hexdigest()
        dest = self.archive / f'sha256-{expected}.json'
        dest.symlink_to(self.source)
        with self.assertRaises(OSError):
            storage.archive_snapshot(self.source, self.archive, expected)
        self.assertTrue(dest.is_symlink())

    def configure_collector(self):
        agents, swarms = pipeline._canonical_topology()
        a, b = self.root / 'agents.json', self.root / 'swarms.json'
        a.write_text(json.dumps({'agents': [
            {'agent_id': aid, 'group_id': group} for aid, group in agents.items()
        ]}), encoding='utf-8')
        b.write_text(json.dumps({'swarms': [
            {'swarm_id': sid, 'members': sorted(ids)} for sid, ids in swarms.items()
        ]}), encoding='utf-8')
        for patcher in (patch.object(pipeline, 'AGENTS', a),
                        patch.object(pipeline, 'SWARMS', b),
                        patch.object(pipeline, 'git_commit', return_value=('a' * 40, None))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_collector_archives_previous_bytes_before_replacement(self):
        self.configure_collector()
        previous = self.source.read_bytes()
        digest = hashlib.sha256(previous).hexdigest()
        result = pipeline.collect(self.source, archive_dir=self.archive)
        self.assertEqual(pipeline.validate(result), [])
        self.assertEqual(pipeline.read_evidence(self.source), result)
        self.assertEqual((self.archive / f'sha256-{digest}.json').read_bytes(), previous)
        self.assertEqual(result['status'], 'PENDING_EVIDENCE')

    def test_collector_archive_failure_preserves_previous_bytes(self):
        self.configure_collector()
        previous = self.source.read_bytes()
        with patch('os.link', side_effect=OSError('archive unavailable')):
            with self.assertRaises(OSError):
                pipeline.collect(self.source, archive_dir=self.archive)
        self.assertEqual(self.source.read_bytes(), previous)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_collector_refuses_archive_in_output_directory(self):
        self.configure_collector()
        previous = self.source.read_bytes()
        with self.assertRaises(ValueError):
            pipeline.collect(self.source, archive_dir=self.root)
        self.assertEqual(self.source.read_bytes(), previous)

    def test_artifact_cli_reports_only_byte_integrity(self):
        script = Path(storage.__file__)
        expected = 'sha256:' + hashlib.sha256(self.source.read_bytes()).hexdigest()
        result = subprocess.run([sys.executable, str(script), 'verify-artifact',
                                 str(self.source), expected], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'PASS_ARTIFACT_BYTES_ONLY')
        bad = subprocess.run([sys.executable, str(script), 'verify-artifact',
                              str(self.source), 'sha256:' + '0' * 64],
                             capture_output=True, text=True, timeout=5)
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn('Traceback', bad.stderr)


if __name__ == '__main__':
    unittest.main()
