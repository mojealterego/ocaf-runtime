import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import evidence_pipeline as ep


class FleetEvidencePersistenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "evidence.json"
        self.out.write_bytes(b"previous evidence\n")
        groups, members = ep._canonical_topology()
        agents = self.root / "agents.json"
        swarms = self.root / "swarms.json"
        agents.write_text(json.dumps({"agents": [
            {"agent_id": aid, "group_id": group} for aid, group in groups.items()
        ]}), encoding="utf-8")
        swarms.write_text(json.dumps({"swarms": [
            {"swarm_id": sid, "members": sorted(ids)} for sid, ids in members.items()
        ]}), encoding="utf-8")
        self.agents = agents
        for patcher in (patch.object(ep, "AGENTS", agents),
                        patch.object(ep, "SWARMS", swarms),
                        patch.object(ep, "git_commit", return_value=("a" * 40, None))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_previous(self):
        self.assertEqual(self.out.read_bytes(), b"previous evidence\n")
        self.assertEqual(set(p.name for p in self.root.iterdir()),
                         {"agents.json", "swarms.json", "evidence.json"})

    def test_replace_failure_preserves_previous_and_cleans_temp(self):
        with patch("os.replace", side_effect=OSError("injected replace failure")):
            with self.assertRaises(OSError):
                ep.collect(self.out)
        self.assert_previous()

    def test_file_sync_failure_preserves_previous_and_cleans_temp(self):
        with patch("os.fsync", side_effect=OSError("injected sync failure")):
            with self.assertRaises(OSError):
                ep.collect(self.out)
        self.assert_previous()

    def test_registry_rejects_duplicate_keys(self):
        raw = self.agents.read_text(encoding="utf-8")
        self.agents.write_text(raw.replace('{"agents":', '{"agents": [], "agents":', 1), encoding="utf-8")
        with self.assertRaises(ValueError):
            ep.collect(self.out)
        self.assert_previous()

    def test_registry_rejects_nonfinite_and_nonobject(self):
        for raw in (b'{"unused": NaN}', b'{"unused": 1e999}', b'[]', b'{}' + b' ' * (4 * 1024 * 1024)):
            with self.subTest(raw=raw[:32]):
                self.agents.write_bytes(raw)
                with self.assertRaises(ValueError):
                    ep.load_registry(self.agents)
        self.assert_previous()

    @unittest.skipUnless(os.name == "posix", "POSIX directory sync")
    def test_directory_sync_failure_reports_uncertain_durability(self):
        real_sync = os.fsync
        def fail_directory(fd):
            import stat
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("injected directory sync failure")
            return real_sync(fd)
        with patch("os.fsync", side_effect=fail_directory):
            with self.assertRaises(OSError):
                ep.collect(self.out)
        self.assertEqual(ep.validate(ep.read_evidence(self.out)), [])
        self.assertEqual(set(p.name for p in self.root.iterdir()),
                         {"agents.json", "swarms.json", "evidence.json"})

    @unittest.skipUnless(os.name == "posix", "POSIX inode semantics")
    def test_success_replaces_inode_without_mutating_open_reader(self):
        with self.out.open("rb") as old:
            record = ep.collect(self.out)
            self.assertEqual(old.read(), b"previous evidence\n")
        self.assertEqual(ep.read_evidence(self.out), record)
        self.assertEqual(ep.validate(record), [])
        self.assertEqual(set(p.name for p in self.root.iterdir()),
                         {"agents.json", "swarms.json", "evidence.json"})


if __name__ == "__main__":
    unittest.main()
