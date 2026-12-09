"""Protect the distinction between historical administrative closure and technical proof for OCAF stage 0.00."""
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]


class Stage000HistoryBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v10 = json.loads(
            (ROOT / "docs/roadmap/canonical_v10_inventory.json").read_text(
                encoding="utf-8"
            )
        )
        cls.v11 = json.loads(
            (ROOT / "docs/roadmap/canonical_v11_inventory.json").read_text(
                encoding="utf-8"
            )
        )
        cls.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cls.audit = (
            ROOT / "docs/audits/STAGE_0_00_SOURCE_RECOVERY_2026-12-09.md"
        ).read_text(encoding="utf-8")
        cls.changelog = (
            ROOT / "docs/roadmap/STAGE_CHANGELOG.md"
        ).read_text(encoding="utf-8")

    def test_v10_and_v11_keep_stage_000_technically_unspecified(self):
        for inventory in (self.v10, self.v11):
            with self.subTest(version=inventory.get("version")):
                row = next(item for item in inventory["main"] if item["id"] == "0.00")
                self.assertEqual(row["status"], "UNSPECIFIED_IN_CURRENT_REPO")
                self.assertEqual(row["source_class"], "NUMBERING_ONLY")
                self.assertEqual(row["source"], "")
                self.assertEqual(row["dependencies"], [])
                self.assertIs(inventory["production_approved"], False)

    def test_readme_marks_only_the_owner_directed_administrative_close(self):
        row = next(
            line
            for line in self.readme.splitlines()
            if re.match(r"^\\|\\s*\\*\\*0\\.00\\*\\*\\s*\\|", line)
        )
        self.assertIn("ETAP UKOŃCZONY", row)
        self.assertIn(
            "w punktach 0.00–0.38 oznacza zamknięcie etapów "
            "zgodnie z dyspozycją właściciela projektu",
            self.readme,
        )
        self.assertIn(
            "a nie niezależnie potwierdzoną gotowość produkcyjną",
            self.readme,
        )

    def test_audit_and_changelog_preserve_the_two_axis_classification(self):
        for label, content in (("audit", self.audit), ("changelog", self.changelog)):
            with self.subTest(document=label):
                self.assertIn("ADMINISTRATIVELY_CLOSED", content)
                self.assertIn("SOURCE_RECOVERY_COMPLETE", content)
                self.assertIn("TECHNICALLY_UNSPECIFIED", content)
                self.assertIn("UNSPECIFIED_IN_CURRENT_REPO", content)
                self.assertIn("2f68df97dbce3994c1a1ca78c9afdae58622ecb7", content)
                self.assertIn("f52e8ba05dc5b0b78597820f040d553dcc304549", content)


if __name__ == "__main__":
    unittest.main()
