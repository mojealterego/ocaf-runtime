"""OmniDoc 0.62: source-bound Typst authoring and reproducible PDF evidence.

The simulated backend creates a deterministic, structurally valid one-page
PDF fixture. TypstCliCompiler is the real-tool adapter and is separately
testable with a fake executable. No production PDF or citation accuracy claim
is made by the simulation backend.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Protocol, Any


class OmniDocError(ValueError):
    """Document contract, citation, compiler or PDF verification failure."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_MAX_SOURCE_BYTES = 2 * 1024 * 1024
_MAX_PDF_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True)
class DocSection:
    section_id: str
    heading: str
    body: str
    citations: tuple[str, ...]


@dataclass(frozen=True)
class CitationSource:
    source_id: str
    locator: str
    sha256: str
    title: str
    trust_label: str


@dataclass(frozen=True)
class DocSpec:
    tenant_id: str
    document_id: str
    template_id: str
    template_version: str
    title: str
    sections: tuple[DocSection, ...]
    citations: tuple[CitationSource, ...]
    locale: str = "en"
    architect_role: str = "Architekt_Typst"


class DocumentCompiler(Protocol):
    compiler_id: str

    def compile(self, source: str) -> bytes:
        """Compile source to PDF bytes or raise OmniDocError."""


def _id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise OmniDocError(f"invalid {field}")
    return value


def _safe_text(value: str, field: str, max_chars: int = 32768) -> str:
    if not isinstance(value, str) or len(value) > max_chars:
        raise OmniDocError(f"{field} is missing or exceeds its size limit")
    if any(ord(char) < 32 and char not in "\n\t\r" for char in value):
        raise OmniDocError(f"{field} contains forbidden control characters")
    return value


def _typst_string(value: str) -> str:
    _safe_text(value, "Typst text")
    return json.dumps(value, ensure_ascii=False)


def _pdf_literal(value: str) -> bytes:
    ascii_text = value.encode("ascii", "replace").decode("ascii")
    escaped = ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return escaped.encode("ascii")


def validate_spec(spec: DocSpec) -> None:
    if not isinstance(spec, DocSpec):
        raise OmniDocError("DocSpec is required")
    for value, name in ((spec.tenant_id, "tenant_id"), (spec.document_id, "document_id"),
                        (spec.template_id, "template_id"), (spec.template_version, "template_version")):
        _id(value, name)
    _safe_text(spec.title, "title", 512)
    if not spec.title.strip():
        raise OmniDocError("document title cannot be empty")
    if not isinstance(spec.locale, str) or not re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", spec.locale):
        raise OmniDocError("locale must be a pinned BCP-47-like identifier")
    if spec.architect_role != "Architekt_Typst":
        raise OmniDocError("document role must be Architekt_Typst")
    if spec.template_version.casefold() in {"latest", "current", "auto"}:
        raise OmniDocError("document template version must be pinned")
    if not isinstance(spec.sections, tuple) or not 1 <= len(spec.sections) <= 128:
        raise OmniDocError("document must contain 1..128 sections")
    if not isinstance(spec.citations, tuple) or len(spec.citations) > 512:
        raise OmniDocError("citation count outside 0..512")
    section_ids: set[str] = set()
    for section in spec.sections:
        if not isinstance(section, DocSection):
            raise OmniDocError("all sections must use DocSection")
        _id(section.section_id, "section_id")
        if section.section_id in section_ids:
            raise OmniDocError("duplicate section id")
        section_ids.add(section.section_id)
        if not _safe_text(section.heading, "section heading", 512).strip():
            raise OmniDocError("section heading cannot be empty")
        _safe_text(section.body, "section body")
        if not isinstance(section.citations, tuple) or len(set(section.citations)) != len(section.citations):
            raise OmniDocError("section citations must be unique")
    citation_map: dict[str, CitationSource] = {}
    for citation in spec.citations:
        if not isinstance(citation, CitationSource):
            raise OmniDocError("all citation records must use CitationSource")
        _id(citation.source_id, "source_id")
        if citation.source_id in citation_map:
            raise OmniDocError("duplicate citation source id")
        if not isinstance(citation.locator, str) or not citation.locator.strip() or len(citation.locator) > 2048:
            raise OmniDocError("citation locator is required and bounded")
        if not isinstance(citation.sha256, str) or not _SHA.fullmatch(citation.sha256):
            raise OmniDocError("citation source digest must be SHA-256")
        _safe_text(citation.title, "citation title", 512)
        _id(citation.trust_label, "trust_label")
        citation_map[citation.source_id] = citation
    referenced = {ref for section in spec.sections for ref in section.citations}
    unknown = referenced - set(citation_map)
    if unknown:
        raise OmniDocError("document references unknown citation ids")
    if sum(len(s.body.encode("utf-8")) for s in spec.sections) > _MAX_SOURCE_BYTES:
        raise OmniDocError("document body exceeds total source limit")


def build_typst_source(spec: DocSpec) -> tuple[str, dict[str, Any]]:
    validate_spec(spec)
    lines = [
        '#set page(paper: "a4", margin: 24pt)',
        '#set text(size: 10pt)',
        f'#set document(title: {_typst_string(spec.title)})',
        f'#align(center)[#text({_typst_string(spec.title)}, weight: "bold", size: 18pt)]',
        f'#text("Template: {_typst_string(spec.template_id)} / {_typst_string(spec.template_version)}")',
        "",
    ]
    source_map: list[dict[str, Any]] = []
    for section in spec.sections:
        heading_line = len(lines) + 1
        lines.append(f'#heading(level: 1)[#text({_typst_string(section.heading)})]')
        body_line = len(lines) + 1
        lines.append(f'#par()[#text({_typst_string(section.body)})]')
        citation_lines: list[dict[str, Any]] = []
        if section.citations:
            for ref in section.citations:
                citation = next(item for item in spec.citations if item.source_id == ref)
                citation_line = len(lines) + 1
                lines.append(
                    f'#text("[{_typst_string(citation.source_id)}] {_typst_string(citation.title)} — {_typst_string(citation.locator)}")'
                )
                citation_lines.append({"source_id": ref, "line": citation_line})
        source_map.append({
            "section_id": section.section_id,
            "heading_line": heading_line,
            "body_line": body_line,
            "citations": citation_lines,
        })
        lines.append("")
    source = "\n".join(lines).rstrip() + "\n"
    if len(source.encode("utf-8")) > _MAX_SOURCE_BYTES:
        raise OmniDocError("generated Typst source exceeds size limit")
    return source, {
        "schema_version": 1,
        "template_id": spec.template_id,
        "template_version": spec.template_version,
        "sections": source_map,
        "citations": [
            {"source_id": item.source_id, "locator": item.locator,
             "sha256": item.sha256, "trust_label": item.trust_label}
            for item in spec.citations
        ],
    }


def _make_pdf(source_digest: str, title: str, section_count: int) -> bytes:
    """Create a deterministic PDF fixture with a valid xref table."""
    text_lines = [
        "OCAF OMNIDOC SIMULATED PDF",
        "Title: " + title,
        "Source SHA256: " + source_digest,
        "Section count: " + str(section_count),
    ]
    commands = ["BT", "/F1 9 Tf", "36 800 Td"]
    for index, line in enumerate(text_lines):
        if index:
            commands.append("0 -14 Td")
        commands.append("(" + _pdf_literal(line).decode("ascii") + ") Tj")
    commands.append("ET")
    stream = ("\n".join(commands) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"endstream",
    ]
    output = bytearray(b"%PDF-1.4\n%OCAF-SIMULATED\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)


def verify_pdf(pdf: bytes, max_bytes: int = _MAX_PDF_BYTES) -> dict[str, Any]:
    if not isinstance(pdf, bytes) or not 100 <= len(pdf) <= max_bytes:
        raise OmniDocError("PDF artifact size outside bounds")
    if not pdf.startswith(b"%PDF-1.") or not pdf.rstrip().endswith(b"%%EOF"):
        raise OmniDocError("PDF header or EOF marker invalid")
    if b"/Type /Catalog" not in pdf or b"/Type /Pages" not in pdf or b"xref\n" not in pdf:
        raise OmniDocError("PDF structural objects are missing")
    page_count = len(re.findall(rb"/Type\s*/Page(?!s)\b", pdf))
    if page_count < 1 or page_count > 10000:
        raise OmniDocError("PDF page tree is invalid")
    if re.search(rb"/Count\s+0\b", pdf):
        raise OmniDocError("PDF declares zero pages")
    return {"status": "PASS", "page_count": page_count, "bytes": len(pdf),
            "pdf_sha256": hashlib.sha256(pdf).hexdigest()}


class SimulatedTypstCompiler:
    """Deterministic PDF fixture backend; not the Typst compiler."""

    compiler_id = "typst-simulation-v1"

    def compile(self, source: str) -> bytes:
        if not isinstance(source, str) or not source.startswith("#set page("):
            raise OmniDocError("Typst source did not pass the compiler preflight")
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        title_match = re.search(r'#set document\(title: ("(?:\\.|[^"\\])*")\)', source)
        title = json.loads(title_match.group(1)) if title_match else "OCAF document"
        section_count = source.count("#heading(level: 1)")
        return _make_pdf(digest, title, section_count)


class TypstCliCompiler:
    """Invoke an explicitly configured Typst binary without a shell."""

    compiler_id = "typst-cli"

    def __init__(self, binary_path: Path, timeout_seconds: int = 30) -> None:
        self.binary_path = binary_path
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 180:
            raise OmniDocError("Typst timeout outside 1..180 seconds")
        self.timeout_seconds = timeout_seconds

    def compile(self, source: str) -> bytes:
        if not isinstance(source, str) or len(source.encode("utf-8")) > _MAX_SOURCE_BYTES:
            raise OmniDocError("Typst source invalid or oversized")
        binary = self.binary_path
        if not binary.is_absolute() or binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise OmniDocError("Typst compiler binary must be an absolute executable regular file")
        with tempfile.TemporaryDirectory(prefix="ocaf-typst-") as directory:
            root = Path(directory).resolve(strict=True)
            source_path = root / "document.typ"
            output_path = root / "document.pdf"
            source_path.write_text(source, encoding="utf-8")
            env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root), "LANG": "C.UTF-8"}
            try:
                result = subprocess.run(
                    [str(binary), "compile", "--root", str(root), str(source_path), str(output_path)],
                    cwd=root, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=self.timeout_seconds, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise OmniDocError("Typst compiler timed out") from exc
            except OSError as exc:
                raise OmniDocError("Typst compiler could not start") from exc
            if result.returncode != 0:
                raise OmniDocError("Typst compiler failed: " + result.stderr.decode("utf-8", "replace")[-512:])
            if output_path.is_symlink() or not output_path.is_file():
                raise OmniDocError("Typst compiler did not produce a regular PDF file")
            pdf = output_path.read_bytes()
            verify_pdf(pdf)
            return pdf


def compile_document(spec: DocSpec, compiler: DocumentCompiler | None = None) -> dict[str, Any]:
    source, source_map = build_typst_source(spec)
    selected = compiler or SimulatedTypstCompiler()
    if not hasattr(selected, "compile") or not isinstance(getattr(selected, "compiler_id", None), str):
        raise OmniDocError("compiler adapter contract invalid")
    pdf = selected.compile(source)
    pdf_evidence = verify_pdf(pdf)
    source_digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    map_digest = hashlib.sha256(json.dumps(source_map, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "stage_id": "0.62",
        "component": "OmniDoc",
        "status": "PASS",
        "tenant_id": spec.tenant_id,
        "document_id": spec.document_id,
        "template_id": spec.template_id,
        "template_version": spec.template_version,
        "compiler_id": selected.compiler_id,
        "typst_source": source,
        "source_sha256": source_digest,
        "source_map": source_map,
        "source_map_sha256": map_digest,
        "pdf_sha256": pdf_evidence["pdf_sha256"],
        "pdf_bytes": len(pdf),
        "pdf_pages": pdf_evidence["page_count"],
        "artifact_kind": "SIMULATED_PDF" if selected.compiler_id == SimulatedTypstCompiler.compiler_id else "TYPST_CLI_PDF",
        "deployment_type": "simulation_only" if selected.compiler_id == SimulatedTypstCompiler.compiler_id else "local_cli",
        "production_approved": False,
        "external_publication": "DENY",
    }
