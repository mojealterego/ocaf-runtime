"""Deterministic infrastructure adapters used by the OmniUX simulation.

No network, Figma account, browser, GPU, WASM runtime, or paid API is used.
The adapters preserve the production-facing contracts and fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import hashlib
import html
import json
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Mapping

from .domain import (
    Bounds,
    DesignDocument,
    DesignNode,
    Finding,
    NodeKind,
    OmniUxError,
    PixelSnapshot,
    TokenKind,
    Viewport,
    color_rgb,
    token_color,
    walk_nodes,
)


class ConnectorFailure(str, Enum):
    NONE = "NONE"
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    MALFORMED = "MALFORMED"


@dataclass(frozen=True, slots=True, repr=False)
class FigmaGrant:
    tenant_id: str
    client_id: str
    scopes: frozenset[str]
    expires_at: int
    access_token: str = field(repr=False)

    def __repr__(self) -> str:
        return (
            "FigmaGrant(tenant_id={!r}, client_id={!r}, scopes={!r}, "
            "expires_at={!r}, access_token='[REDACTED]')"
        ).format(self.tenant_id, self.client_id, sorted(self.scopes), self.expires_at)


class FixtureFigmaConnector:
    """OAuth- and tenant-bound Figma MCP simulator with deterministic faults."""

    REQUIRED_SCOPE = "file_content:read"

    def __init__(
        self,
        documents: Mapping[tuple[str, str], str | bytes],
        *,
        expected_access_token: str,
        failure: ConnectorFailure = ConnectorFailure.NONE,
    ) -> None:
        if not expected_access_token:
            raise OmniUxError("fixture access token cannot be empty")
        self._documents = dict(documents)
        self._expected_token_sha256 = hashlib.sha256(expected_access_token.encode()).hexdigest()
        self.failure = failure
        self.calls = 0

    def fetch_design(self, *, trusted_tenant: str, file_id: str, grant: object, now_unix: int) -> str | bytes:
        self.calls += 1
        if not isinstance(grant, FigmaGrant):
            raise OmniUxError("missing typed Figma OAuth grant")
        if grant.tenant_id != trusted_tenant:
            raise OmniUxError("OAuth tenant does not match authenticated tenant")
        if not isinstance(grant.client_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", grant.client_id):
            raise OmniUxError("Figma OAuth client identity is invalid")
        if not isinstance(grant.scopes, frozenset) or any(not isinstance(scope, str) for scope in grant.scopes):
            raise OmniUxError("Figma OAuth scope set is invalid")
        if self.REQUIRED_SCOPE not in grant.scopes:
            raise OmniUxError("Figma OAuth grant lacks file_content:read")
        if type(now_unix) is not int or now_unix <= 0 or type(grant.expires_at) is not int or grant.expires_at <= now_unix:
            raise OmniUxError("Figma OAuth grant is expired or has invalid time")
        if not isinstance(grant.access_token, str) or not (16 <= len(grant.access_token) <= 4096):
            raise OmniUxError("Figma OAuth access token is invalid")
        actual = hashlib.sha256(grant.access_token.encode()).hexdigest()
        if actual != self._expected_token_sha256:
            raise OmniUxError("Figma OAuth token rejected")
        if self.failure is ConnectorFailure.TIMEOUT:
            raise TimeoutError("Figma connector timed out")
        if self.failure is ConnectorFailure.UNAVAILABLE:
            raise ConnectionError("Figma connector is unavailable")
        if self.failure is ConnectorFailure.MALFORMED:
            return b"{malformed-fixture"
        try:
            return self._documents[(trusted_tenant, file_id)]
        except KeyError as exc:
            raise OmniUxError("Figma file is not available to this tenant") from exc


@dataclass(frozen=True, slots=True)
class FrontendElement:
    tag: str
    attributes: tuple[tuple[str, str], ...]
    text: str
    children: tuple["FrontendElement", ...]
    node_id: str


@dataclass(frozen=True, slots=True)
class FrontendArtifact:
    target: str
    markup: str
    source: str
    css: str
    cst_json: str
    source_sha256: str
    css_sha256: str
    cst_sha256: str
    build_status: str


def _css_name(value: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")


def _class_name(node_id: str) -> str:
    return "uix-" + hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:12]


def _element_for(node: DesignNode) -> FrontendElement:
    tag_by_kind = {
        NodeKind.FRAME: "section",
        NodeKind.TEXT: "p",
        NodeKind.HEADING: f"h{node.heading_level}",
        NodeKind.BUTTON: "button",
        NodeKind.INPUT: "input",
        NodeKind.IMAGE: "img",
    }
    attrs: list[tuple[str, str]] = [("class", _class_name(node.node_id))]
    if node.kind is NodeKind.BUTTON:
        attrs.append(("type", "button"))
        label = node.accessible_name or node.text
        if label:
            attrs.append(("aria-label", label))
    elif node.kind is NodeKind.INPUT:
        if node.accessible_name:
            attrs.append(("aria-label", node.accessible_name))
        attrs.append(("type", "text"))
    elif node.kind is NodeKind.IMAGE:
        attrs.append(("alt", node.alt_text))
    return FrontendElement(
        tag=tag_by_kind[node.kind],
        attributes=tuple(attrs),
        text=node.text,
        children=tuple(_element_for(child) for child in node.children),
        node_id=node.node_id,
    )


def _markup(element: FrontendElement, target: str) -> str:
    attr_name = "className" if target == "react" else "class"
    attrs = []
    for key, value in element.attributes:
        rendered_key = attr_name if key == "class" else key
        attrs.append(f'{rendered_key}="{html.escape(value, quote=True)}"')
    rendered_attrs = (" " + " ".join(attrs)) if attrs else ""
    if element.tag in {"img", "input"}:
        return f"<{element.tag}{rendered_attrs} />"
    body = html.escape(element.text, quote=False)
    body += "".join(_markup(child, target) for child in element.children)
    return f"<{element.tag}{rendered_attrs}>{body}</{element.tag}>"

def _rust_string(value: str) -> str:
    escaped = []
    for char in value:
        code = ord(char)
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif code < 0x20 or code == 0x7F:
            escaped.append(f"\\u{{{code:x}}}")
        elif code > 0x7E:
            escaped.append(f"\\u{{{code:x}}}")
        else:
            escaped.append(char)
    return '"' + "".join(escaped) + '"'


def _yew_markup(element: FrontendElement) -> str:
    attrs = []
    for key, value in element.attributes:
        attrs.append(f'{key}={_rust_string(value)}')
    rendered_attrs = (" " + " ".join(attrs)) if attrs else ""
    if element.tag in {"img", "input"}:
        return f"<{element.tag}{rendered_attrs} />"
    body = ""
    if element.text:
        body += "{ " + _rust_string(element.text) + " }"
    body += "".join(_yew_markup(child) for child in element.children)
    return f"<{element.tag}{rendered_attrs}>{body}</{element.tag}>"


def _walk_elements(root: FrontendElement):
    yield root
    for child in root.children:
        yield from _walk_elements(child)


class FrontendCstGenerator:
    """Typed IR -> deterministic markup/source/CSS; never evaluates design text."""

    SUPPORTED_TARGETS = frozenset({"react", "svelte", "yew"})
    MAX_OUTPUT_BYTES = 512 * 1024
    FORBIDDEN_SOURCE = ("eval(", "new function(")

    def compile(self, document: DesignDocument, target: str) -> FrontendArtifact:
        if target not in self.SUPPORTED_TARGETS:
            raise OmniUxError("unsupported frontend target")
        elements = tuple(_element_for(node) for node in document.nodes)
        cst = FrontendElement("main", (("class", "omniux-root"),), "", elements, "root")
        markup = _markup(cst, target)
        if target == "react":
            source = "import React from 'react';\nexport function OmniUxGenerated() { return (" + markup + "); }\n"
        elif target == "svelte":
            source = "<script lang=\"ts\">\n  // Generated from a validated, tenant-scoped design IR.\n</script>\n" + markup + "\n"
        else:
            source = "use yew::prelude::*;\n#[function_component(OmniUxGenerated)]\npub fn omniux_generated() -> Html {\n    yew::html! {\n" + _yew_markup(cst) + "\n    }\n}\n"
        css = self._css(document)
        if len((source + css).encode("utf-8")) > self.MAX_OUTPUT_BYTES:
            raise OmniUxError("generated frontend artifact exceeds size limit")
        # User copy is escaped and may legitimately contain words such as
        # innerHTML. Check executable attributes on the typed CST instead.
        for element in _walk_elements(cst):
            for key, value in element.attributes:
                if key.lower().startswith("on") or (key.lower() in {"href", "src"} and value.strip().lower().startswith("javascript:")):
                    raise OmniUxError("generated CST contains an unsafe attribute")
        if "eval(" in source or "new Function(" in source:
            raise OmniUxError("generated source contains an unsafe execution primitive")
        try:
            ET.fromstring(markup)
        except ET.ParseError as exc:
            raise OmniUxError("generated typed markup failed structural validation") from exc
        if not source or not css or "omniux-root" not in source:
            raise OmniUxError("frontend build contract incomplete")
        cst_json = json.dumps(_element_to_dict(cst), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return FrontendArtifact(
            target=target,
            markup=markup,
            source=source,
            css=css,
            cst_json=cst_json,
            source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
            css_sha256=hashlib.sha256(css.encode("utf-8")).hexdigest(),
            cst_sha256=hashlib.sha256(cst_json.encode("utf-8")).hexdigest(),
            build_status="SIMULATED_TYPED_CST_BUILD_PASS",
        )

    @staticmethod
    def _css(document: DesignDocument) -> str:
        lines = [":root {"]
        normalized_names = [_css_name(name) for name in document.tokens]
        if len(normalized_names) != len(set(normalized_names)):
            raise OmniUxError("design token names collide after CSS normalization")
        for name, token in sorted(document.tokens.items()):
            css_name = _css_name(name)
            if token.kind is TokenKind.COLOR:
                value = str(token.value)
            elif token.kind in (TokenKind.LENGTH, TokenKind.FONT_SIZE):
                value = f"{token.value}px"
            elif token.kind is TokenKind.FONT_FAMILY:
                value = '"' + str(token.value).replace('"', "") + '"'
            else:
                raise OmniUxError("unsupported design token at compile time")
            lines.append(f"  --uix-{css_name}: {value};")
        lines.append("}")
        lines.append("button, input { min-width: 44px; min-height: 44px; }")
        for node in walk_nodes(document.nodes):
            declarations = []
            for style, property_name in (
                ("background", "background-color"),
                ("foreground", "color"),
                ("font_size", "font-size"),
                ("font_family", "font-family"),
                ("spacing", "padding"),
                ("radius", "border-radius"),
            ):
                token_name = node.styles.get(style)
                if token_name:
                    declarations.append(f"  {property_name}: var(--uix-{_css_name(token_name)});")
            if node.layout is not None and node.layout.mode.value != "NONE":
                declarations.extend((
                    "  display: flex;",
                    f"  flex-direction: {'row' if node.layout.mode.value == 'HORIZONTAL' else 'column'};",
                    f"  gap: {node.layout.gap}px;",
                    f"  padding: {node.layout.padding}px;",
                    f"  justify-content: {dict(START='flex-start', CENTER='center', END='flex-end', SPACE_BETWEEN='space-between')[node.layout.justify]};",
                    f"  align-items: {dict(START='flex-start', CENTER='center', END='flex-end', STRETCH='stretch')[node.layout.align]};",
                ))
            if declarations:
                lines.append(f".{_class_name(node.node_id)} {{")
                lines.extend(declarations)
                lines.append("}")
                if node.layout is not None and node.layout.mode.value == "HORIZONTAL":
                    lines.append(f"@media (max-width: {node.layout.stack_below}px) {{ .{_class_name(node.node_id)} {{ flex-direction: column; }} }}")
        return "\n".join(lines) + "\n"


def _element_to_dict(element: FrontendElement) -> dict[str, object]:
    return {
        "tag": element.tag,
        "attributes": list(element.attributes),
        "text": element.text,
        "node_id": element.node_id,
        "children": [_element_to_dict(child) for child in element.children],
    }


class SoftwarePixelRenderer:
    """Geometry/color rasterizer for viewport simulation; not a browser renderer."""

    MAX_PIXELS = 2_500_000

    @staticmethod
    def _blend_rect(buffer: bytearray, width: int, height: int, x: int, y: int, w: int, h: int, rgb: tuple[int, int, int]) -> None:
        left, top = max(0, x), max(0, y)
        right, bottom = min(width, x + max(0, w)), min(height, y + max(0, h))
        if right <= left or bottom <= top:
            return
        row = bytes(rgb) * (right - left)
        for row_index in range(top, bottom):
            start = (row_index * width + left) * 3
            buffer[start:start + len(row)] = row

    @staticmethod
    def _layout_children(node: DesignNode, bounds: Bounds, viewport: Viewport) -> list[tuple[DesignNode, Bounds]]:
        children = list(node.children)
        if not children or node.layout is None or node.layout.mode.value == "NONE":
            return [(child, child.bounds) for child in children]
        layout = node.layout
        mode = layout.mode.value
        if mode == "HORIZONTAL" and viewport.width <= layout.stack_below:
            mode = "VERTICAL"
        padding = layout.padding
        gap = layout.gap
        inner_width = max(0, bounds.width - 2 * padding)
        inner_height = max(0, bounds.height - 2 * padding)
        main_sizes = [child.bounds.width if mode == "HORIZONTAL" else child.bounds.height for child in children]
        available_main = inner_width if mode == "HORIZONTAL" else inner_height
        total_main = sum(main_sizes) + gap * max(0, len(children) - 1)
        extra = max(0, available_main - total_main)
        if layout.justify == "CENTER":
            cursor = extra // 2
        elif layout.justify == "END":
            cursor = extra
        else:
            cursor = 0
        actual_gap = gap
        if layout.justify == "SPACE_BETWEEN" and len(children) > 1:
            actual_gap += extra // (len(children) - 1)
        positioned: list[tuple[DesignNode, Bounds]] = []
        for child, main_size in zip(children, main_sizes):
            child_width, child_height = child.bounds.width, child.bounds.height
            if mode == "HORIZONTAL":
                child_x = bounds.x + padding + cursor
                if layout.align == "CENTER":
                    child_y = bounds.y + padding + max(0, (inner_height - child_height) // 2)
                elif layout.align == "END":
                    child_y = bounds.y + padding + max(0, inner_height - child_height)
                else:
                    child_y = bounds.y + padding
                if layout.align == "STRETCH":
                    child_height = inner_height
            else:
                child_y = bounds.y + padding + cursor
                if layout.align == "CENTER":
                    child_x = bounds.x + padding + max(0, (inner_width - child_width) // 2)
                elif layout.align == "END":
                    child_x = bounds.x + padding + max(0, inner_width - child_width)
                else:
                    child_x = bounds.x + padding
                if layout.align == "STRETCH":
                    child_width = inner_width
            positioned.append((child, Bounds(child_x, child_y, max(1, child_width), max(1, child_height))))
            cursor += main_size + actual_gap
        return positioned

    def render(self, document: DesignDocument, viewport: Viewport) -> PixelSnapshot:
        viewport.validate()
        total_pixels = viewport.width * viewport.height
        if total_pixels > self.MAX_PIXELS:
            raise OmniUxError("viewport raster exceeds pixel budget")
        buffer = bytearray(b"\xff" * (total_pixels * 3))
        scale = min(viewport.width / document.canvas_width, viewport.height / document.canvas_height)
        offset_x = int((viewport.width - document.canvas_width * scale) / 2)
        offset_y = int((viewport.height - document.canvas_height * scale) / 2)
        pending: list[tuple[DesignNode, Bounds]] = [(node, node.bounds) for node in reversed(document.nodes)]
        ordered: list[tuple[DesignNode, Bounds]] = []
        while pending:
            node, bounds = pending.pop()
            ordered.append((node, bounds))
            children = self._layout_children(node, bounds, viewport)
            pending.extend(reversed(children))
        for node, bounds in ordered:
            x = offset_x + round(bounds.x * scale)
            y = offset_y + round(bounds.y * scale)
            width = max(1, round(bounds.width * scale))
            height = max(1, round(bounds.height * scale))
            if node.kind in (NodeKind.BUTTON, NodeKind.INPUT):
                width = max(width, min(44, viewport.width))
                height = max(height, min(44, viewport.height))
            background_name = node.styles.get("background")
            if background_name:
                background = token_color(document, background_name, "#ffffff")
                self._blend_rect(buffer, viewport.width, viewport.height, x, y, width, height, color_rgb(background))
            foreground_name = node.styles.get("foreground")
            if node.text and foreground_name:
                foreground = token_color(document, foreground_name, "#000000")
                text_width = min(max(2, len(node.text) * max(1, round(3 * scale))), max(2, width - 8))
                self._blend_rect(buffer, viewport.width, viewport.height, x + 4, y + max(2, height // 2), text_width, 2, color_rgb(foreground))
        rgb = bytes(buffer)
        return PixelSnapshot(viewport=viewport, rgb=rgb, sha256=hashlib.sha256(rgb).hexdigest())


class AccessibilityAuditor:
    """WCAG contrast and structural accessibility checks over the typed design IR."""

    def audit(self, document: DesignDocument, viewports: tuple[Viewport, ...]) -> tuple[Finding, ...]:
        findings: list[Finding] = []
        heading_levels: list[tuple[str, int]] = []
        for node in walk_nodes(document.nodes):
            if node.kind is NodeKind.BUTTON and not (node.accessible_name.strip() or node.text.strip()):
                findings.append(Finding("BUTTON_NAME_MISSING", "ERROR", node.node_id, "Button has no accessible name."))
            if node.kind is NodeKind.INPUT and not node.accessible_name.strip():
                findings.append(Finding("INPUT_LABEL_MISSING", "ERROR", node.node_id, "Input has no accessible label."))
            if node.kind is NodeKind.IMAGE and not node.alt_text.strip():
                findings.append(Finding("IMAGE_ALT_MISSING", "ERROR", node.node_id, "Image has no alternative text."))
            if node.kind is NodeKind.HEADING:
                heading_levels.append((node.node_id, node.heading_level))
            foreground_name = node.styles.get("foreground")
            background_name = node.styles.get("background")
            if node.kind is NodeKind.HEADING and not node.text.strip():
                findings.append(Finding("HEADING_TEXT_MISSING", "ERROR", node.node_id, "Heading has no text."))
            if node.kind in (NodeKind.TEXT, NodeKind.HEADING, NodeKind.BUTTON, NodeKind.INPUT) and foreground_name and background_name:
                foreground = token_color(document, foreground_name, "#000000")
                background = token_color(document, background_name, "#ffffff")
                from .domain import contrast_ratio
                ratio = contrast_ratio(foreground, background)
                font_token_name = node.styles.get("font_size")
                font_size = 0
                if font_token_name:
                    font_size = int(document.tokens[font_token_name].value)
                threshold = 3.0 if font_size >= 24 else 4.5
                if ratio < threshold:
                    findings.append(Finding("CONTRAST_LOW", "ERROR", node.node_id, f"Contrast {ratio:.2f}:1 is below {threshold:.1f}:1."))
            if node.bounds.x + node.bounds.width > document.canvas_width or node.bounds.y + node.bounds.height > document.canvas_height:
                findings.append(Finding("LAYOUT_OVERFLOW", "ERROR", node.node_id, "Node bounds exceed the design canvas."))
            if node.kind in (NodeKind.BUTTON, NodeKind.INPUT) and (node.bounds.width < 44 or node.bounds.height < 44):
                findings.append(Finding("TARGET_TOO_SMALL", "ERROR", node.node_id, "Interactive target is smaller than the 44x44 design minimum; bounded refiner may enlarge it."))
        previous = 0
        for node_id, level in heading_levels:
            if previous == 0 and level != 1:
                findings.append(Finding("HEADING_SEQUENCE", "WARNING", node_id, "First heading should be level 1."))
            elif previous and level > previous + 1:
                findings.append(Finding("HEADING_SEQUENCE", "ERROR", node_id, "Heading level skips a hierarchy level."))
            previous = level
        return tuple(findings)


class SqliteOmniUxStore:
    """Tenant-scoped idempotent artifact and immutable visual-baseline store."""

    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            db_path = Path(path)
            if db_path.exists() and db_path.is_symlink():
                raise OmniUxError("database symlink is not allowed")
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=False)
        if path != ":memory:":
            Path(path).chmod(0o600)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=5000")
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(
            "CREATE TABLE IF NOT EXISTS omniux_artifacts ("
            "tenant_id TEXT NOT NULL, file_id TEXT NOT NULL, revision INTEGER NOT NULL, target TEXT NOT NULL, "
            "artifact_sha256 TEXT NOT NULL, source_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, "
            "PRIMARY KEY(tenant_id,file_id,revision,target,artifact_sha256));"
            "CREATE TABLE IF NOT EXISTS omniux_visual_baselines ("
            "tenant_id TEXT NOT NULL, file_id TEXT NOT NULL, viewport_width INTEGER NOT NULL, "
            "viewport_height INTEGER NOT NULL, pixel_sha256 TEXT NOT NULL, rgb BLOB NOT NULL, "
            "PRIMARY KEY(tenant_id,file_id,viewport_width,viewport_height));"
        )

    def save_artifact(self, tenant_id: str, file_id: str, revision: int, target: str, artifact_sha256: str, source_sha256: str, payload_json: str) -> str:
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", tenant_id)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", file_id)
            or target not in FrontendCstGenerator.SUPPORTED_TARGETS
            or type(revision) is not int
            or revision < 1
            or len(payload_json.encode("utf-8")) > FrontendCstGenerator.MAX_OUTPUT_BYTES * 2
            or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha256)
            or not re.fullmatch(r"[0-9a-f]{64}", source_sha256)
            or hashlib.sha256(payload_json.encode("utf-8")).hexdigest() != artifact_sha256
        ):
            raise OmniUxError("invalid artifact key, size or content digest")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                source_rows = self._db.execute(
                    "SELECT DISTINCT source_sha256 FROM omniux_artifacts WHERE tenant_id=? AND file_id=? AND revision=?",
                    (tenant_id, file_id, revision),
                ).fetchall()
                if source_rows and any(row[0] != source_sha256 for row in source_rows):
                    raise OmniUxError("Figma revision bytes changed without a revision increment")
                existing = self._db.execute(
                    "SELECT source_sha256 FROM omniux_artifacts WHERE tenant_id=? AND file_id=? AND revision=? AND target=? AND artifact_sha256=?",
                    (tenant_id, file_id, revision, target, artifact_sha256),
                ).fetchone()
                if existing:
                    if existing[0] != source_sha256:
                        raise OmniUxError("stored artifact source digest conflict")
                    self._db.execute("COMMIT")
                    return "REPLAY"
                self._db.execute(
                    "INSERT INTO omniux_artifacts VALUES(?,?,?,?,?,?,?)",
                    (tenant_id, file_id, revision, target, artifact_sha256, source_sha256, payload_json),
                )
                self._db.execute("COMMIT")
                return "CREATED"
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def load_baseline(self, tenant_id: str, file_id: str, viewport: Viewport) -> PixelSnapshot | None:
        with self._lock:
            row = self._db.execute(
                "SELECT pixel_sha256,rgb FROM omniux_visual_baselines WHERE tenant_id=? AND file_id=? AND viewport_width=? AND viewport_height=?",
                (tenant_id, file_id, viewport.width, viewport.height),
            ).fetchone()
        if row is None:
            return None
        expected_bytes = viewport.width * viewport.height * 3
        snapshot = PixelSnapshot(viewport=viewport, rgb=bytes(row[1]), sha256=row[0])
        if len(snapshot.rgb) != expected_bytes or hashlib.sha256(snapshot.rgb).hexdigest() != snapshot.sha256:
            raise OmniUxError("stored visual baseline failed integrity verification")
        return snapshot

    def save_baseline(self, tenant_id: str, file_id: str, snapshot: PixelSnapshot) -> str:
        snapshot.viewport.validate()
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", tenant_id)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", file_id)
            or len(snapshot.rgb) != snapshot.viewport.width * snapshot.viewport.height * 3
            or hashlib.sha256(snapshot.rgb).hexdigest() != snapshot.sha256
        ):
            raise OmniUxError("invalid visual baseline")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT pixel_sha256 FROM omniux_visual_baselines WHERE tenant_id=? AND file_id=? AND viewport_width=? AND viewport_height=?",
                    (tenant_id, file_id, snapshot.viewport.width, snapshot.viewport.height),
                ).fetchone()
                if row:
                    if row[0] != snapshot.sha256:
                        raise OmniUxError("visual baseline already exists with different pixels")
                    self._db.execute("COMMIT")
                    return "REPLAY"
                self._db.execute(
                    "INSERT INTO omniux_visual_baselines VALUES(?,?,?,?,?,?)",
                    (tenant_id, file_id, snapshot.viewport.width, snapshot.viewport.height, snapshot.sha256, sqlite3.Binary(snapshot.rgb)),
                )
                self._db.execute("COMMIT")
                return "CREATED"
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def replace_baseline(self, tenant_id: str, file_id: str, snapshot: PixelSnapshot, expected_sha256: str) -> str:
        snapshot.viewport.validate()
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", tenant_id)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", file_id)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        ):
            raise OmniUxError("baseline replacement requires valid tenant, file and expected digest")
        if (
            len(snapshot.rgb) != snapshot.viewport.width * snapshot.viewport.height * 3
            or hashlib.sha256(snapshot.rgb).hexdigest() != snapshot.sha256
        ):
            raise OmniUxError("replacement visual baseline failed digest validation")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT pixel_sha256 FROM omniux_visual_baselines WHERE tenant_id=? AND file_id=? AND viewport_width=? AND viewport_height=?",
                    (tenant_id, file_id, snapshot.viewport.width, snapshot.viewport.height),
                ).fetchone()
                if row is None or row[0] != expected_sha256:
                    raise OmniUxError("visual baseline compare-and-swap rejected")
                self._db.execute(
                    "UPDATE omniux_visual_baselines SET pixel_sha256=?,rgb=? WHERE tenant_id=? AND file_id=? AND viewport_width=? AND viewport_height=?",
                    (snapshot.sha256, sqlite3.Binary(snapshot.rgb), tenant_id, file_id, snapshot.viewport.width, snapshot.viewport.height),
                )
                self._db.execute("COMMIT")
                return "REPLACED"
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._db.close()
                self._closed = True
