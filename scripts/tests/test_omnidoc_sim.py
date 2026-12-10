import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from scripts.omnidoc_sim import (
    CitationSource, DocSection, DocSpec, OmniDocError, SimulatedTypstCompiler,
    TypstCliCompiler, build_typst_source, compile_document, verify_pdf,
)


def spec(**changes):
    source = CitationSource("src-1", "docs/source.md#section-2",
                            hashlib.sha256(b"source").hexdigest(),
                            "Source title", "VERIFIED_FIXTURE")
    values = {
        "tenant_id": "tenant-a", "document_id": "doc-001",
        "template_id": "report", "template_version": "v1",
        "title": 'Quarterly "OCAF" report',
        "sections": (
            DocSection("summary", "Executive summary", "Text with #tag and \\ slash.", ("src-1",)),
            DocSection("methods", "Methods", "Deterministic engineering simulation.", ()),
        ),
        "citations": (source,),
        "locale": "en",
    }
    values.update(changes)
    return DocSpec(**values)


class SourceAndCitationTests(unittest.TestCase):
    def test_builds_pinned_typst_source_and_source_map(self):
        source, source_map = build_typst_source(spec())
        self.assertIn('#set page(paper: "a4"', source)
        self.assertIn(r'\"OCAF\"', source)
        self.assertIn('#text("Template: report / v1")', source)
        self.assertIn('#text("[src-1] Source title — docs/source.md#section-2")', source)
        self.assertNotIn('Template: "report"', source)
        self.assertEqual(len(source_map["sections"]), 2)
        self.assertEqual(source_map["sections"][0]["citations"][0]["source_id"], "src-1")
        self.assertEqual(len(source_map["citations"][0]["sha256"]), 64)

    def test_rejects_missing_or_unknown_citations_and_duplicate_ids(self):
        with self.assertRaises(OmniDocError):
            build_typst_source(spec(sections=(DocSection("s", "Heading", "Body", ("missing",)),)))
        with self.assertRaises(OmniDocError):
            build_typst_source(spec(sections=(DocSection("s", "A", "B", ()),
                                              DocSection("s", "C", "D", ()))))
        with self.assertRaises(OmniDocError):
            build_typst_source(spec(citations=(spec().citations[0], spec().citations[0])))

    def test_rejects_invalid_template_locale_digest_and_controls(self):
        cases = (
            spec(template_version="latest"),
            spec(architect_role="UntrustedRole"),
            spec(locale="ENGLISH"),
            spec(title=""),
            spec(sections=(DocSection("s", "heading", "body\x00bad", ()),)),
            spec(citations=(CitationSource("source", "locator", "invalid", "title", "FIXTURE"),)),
        )
        for document in cases:
            with self.subTest(document=document), self.assertRaises(OmniDocError):
                build_typst_source(document)


class PdfCompilationTests(unittest.TestCase):
    def test_simulated_compilation_is_deterministic_and_source_bound(self):
        first = compile_document(spec())
        second = compile_document(spec())
        self.assertEqual(first["source_sha256"], second["source_sha256"])
        self.assertEqual(first["pdf_sha256"], second["pdf_sha256"])
        self.assertEqual(first["artifact_kind"], "SIMULATED_PDF")
        self.assertEqual(first["pdf_pages"], 1)
        self.assertFalse(first["production_approved"])

    def test_pdf_verifier_rejects_fake_or_truncated_artifacts(self):
        for pdf in (b"", b"%PDF-1.4 not a pdf", b"%PDF-1.4\n%%EOF"):
            with self.subTest(pdf=pdf), self.assertRaises(OmniDocError):
                verify_pdf(pdf)

    def test_typst_cli_adapter_uses_exec_without_shell_and_verifies_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "fake-typst"
            binary.write_text(
                "#!/usr/bin/env python3\n"
                "import pathlib,sys\n"
                "out=pathlib.Path(sys.argv[-1])\n"
                "out.write_bytes(b'%PDF-1.4\\n1 0 obj << /Type /Catalog >> endobj\\n2 0 obj << /Type /Pages /Count 1 >> endobj\\n3 0 obj << /Type /Page >> endobj\\nxref\\n%%EOF\\n')\n",
                encoding="utf-8",
            )
            binary.chmod(0o700)
            compiler = TypstCliCompiler(binary)
            result = compile_document(spec(), compiler)
            self.assertEqual(result["artifact_kind"], "TYPST_CLI_PDF")
            self.assertEqual(result["compiler_id"], "typst-cli")
            self.assertFalse(result["production_approved"])

    def test_typst_cli_rejects_missing_binary_and_times_out(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing"
            with self.assertRaises(OmniDocError):
                TypstCliCompiler(missing).compile("#set page()")
            slow = Path(directory) / "slow-typst"
            slow.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(2)\n", encoding="utf-8")
            slow.chmod(0o700)
            with self.assertRaises(OmniDocError):
                TypstCliCompiler(slow, timeout_seconds=1).compile("#set page()")


if __name__ == "__main__":
    unittest.main()
