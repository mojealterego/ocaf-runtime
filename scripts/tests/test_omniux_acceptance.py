"""Tests for the fail-closed OmniUX Git provenance gate."""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from omniux_acceptance import AcceptanceError, REGISTERED_PATHS, verify_source_tree  # noqa: E402


class OmniUxAcceptanceGateTests(unittest.TestCase):
    def make_repository(self, content: bytes = b"trusted source\n") -> tuple[tempfile.TemporaryDirectory, Path, str]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        for relative in REGISTERED_PATHS:
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content if relative.endswith("domain.py") else b"registered fixture\n")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "OmniUX Test"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "omniux-test@example.invalid"], cwd=root, check=True)
        subprocess.run(["git", "add", "--all"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=root, check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        return temporary, root, head

    def test_registered_source_bytes_match_head(self):
        temporary, root, head = self.make_repository()
        self.addCleanup(temporary.cleanup)
        result = verify_source_tree(root, head)
        self.assertEqual(result["head_sha"], head)
        self.assertIn("scripts/omniux/domain.py", result["files"])

    def test_modified_registered_source_is_rejected(self):
        temporary, root, head = self.make_repository()
        self.addCleanup(temporary.cleanup)
        (root / "scripts" / "omniux" / "domain.py").write_bytes(b"tampered\n")
        with self.assertRaises(AcceptanceError):
            verify_source_tree(root, head)

    def test_expected_head_mismatch_is_rejected(self):
        temporary, root, head = self.make_repository()
        self.addCleanup(temporary.cleanup)
        (root / "scripts" / "omniux" / "__init__.py").write_text("", encoding="utf-8")
        with self.assertRaises(AcceptanceError):
            verify_source_tree(root, "0" * 40)

    def test_symlinked_registered_source_is_rejected(self):
        temporary, root, head = self.make_repository()
        self.addCleanup(temporary.cleanup)
        target = root / "trusted.py"
        target.write_text("trusted\n", encoding="utf-8")
        (root / "scripts" / "omniux" / "__init__.py").unlink()
        (root / "scripts" / "omniux" / "__init__.py").symlink_to(target)
        with self.assertRaises(AcceptanceError):
            verify_source_tree(root, head)


if __name__ == "__main__":
    unittest.main()
