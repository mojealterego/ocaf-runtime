"""Domain model and strict parser for the bounded OCAF OmniUX design contract.

This module contains no network, browser, filesystem, or database access.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
from typing import Any, Iterator, Mapping

MAX_DOCUMENT_BYTES = 256 * 1024
MAX_NODES = 512
MAX_DEPTH = 16
MAX_TOKENS = 256
MAX_CANVAS = 8192
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_FONT_RE = re.compile(r"^[A-Za-z0-9 _,-]{1,80}$")


class OmniUxError(ValueError):
    """A rejected design contract or invalid state transition."""


class NodeKind(str, Enum):
    FRAME = "FRAME"
    TEXT = "TEXT"
    HEADING = "HEADING"
    BUTTON = "BUTTON"
    INPUT = "INPUT"
    IMAGE = "IMAGE"


class TokenKind(str, Enum):
    COLOR = "color"
    LENGTH = "length"
    FONT_SIZE = "font_size"
    FONT_FAMILY = "font_family"


class LayoutMode(str, Enum):
    NONE = "NONE"
    HORIZONTAL = "HORIZONTAL"
    VERTICAL = "VERTICAL"


@dataclass(frozen=True, slots=True)
class LayoutSpec:
    mode: LayoutMode
    gap: int
    padding: int
    justify: str
    align: str
    stack_below: int


@dataclass(frozen=True, slots=True)
class Bounds:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class DesignToken:
    name: str
    kind: TokenKind
    value: str | int


@dataclass(frozen=True, slots=True)
class DesignNode:
    node_id: str
    kind: NodeKind
    name: str
    bounds: Bounds
    styles: Mapping[str, str]
    text: str = ""
    alt_text: str = ""
    accessible_name: str = ""
    heading_level: int = 0
    layout: LayoutSpec | None = None
    children: tuple["DesignNode", ...] = ()


@dataclass(frozen=True, slots=True)
class DesignDocument:
    tenant_id: str
    file_id: str
    revision: int
    name: str
    canvas_width: int
    canvas_height: int
    tokens: Mapping[str, DesignToken]
    nodes: tuple[DesignNode, ...]
    source_sha256: str


@dataclass(frozen=True, slots=True)
class Viewport:
    width: int
    height: int

    def validate(self) -> None:
        if not (320 <= self.width <= 1920 and 480 <= self.height <= 2160):
            raise OmniUxError("viewport outside supported simulation bounds")


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    severity: str
    node_id: str
    message: str


@dataclass(frozen=True, slots=True)
class PixelSnapshot:
    viewport: Viewport
    rgb: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class PixelDiff:
    viewport: Viewport
    changed_pixels: int
    total_pixels: int
    changed_ratio: float
    baseline_sha256: str
    current_sha256: str


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in pairs:
        if key in output:
            raise OmniUxError("duplicate JSON key")
        output[key] = value
    return output


def _reject_constant(_value: str) -> None:
    raise OmniUxError("non-finite JSON number is forbidden")


def _keys(value: Mapping[str, Any], required: set[str], optional: set[str], where: str) -> None:
    if not isinstance(value, Mapping):
        raise OmniUxError(f"{where} must be an object")
    keys = set(value)
    if not required.issubset(keys) or not keys.issubset(required | optional):
        raise OmniUxError(f"{where} has missing or unknown fields")


def _valid_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise OmniUxError(f"invalid {label}")
    return value


def _valid_text(value: Any, label: str, maximum: int, allow_empty: bool = True) -> str:
    if not isinstance(value, str) or len(value) > maximum or (not allow_empty and not value.strip()):
        raise OmniUxError(f"invalid {label}")
    if any(ord(ch) < 0x20 and ch not in "\n\r\t" for ch in value):
        raise OmniUxError(f"control character in {label}")
    return value


def _parse_token(name: str, payload: Any) -> DesignToken:
    if not _TOKEN_RE.fullmatch(name):
        raise OmniUxError("invalid design token name")
    _keys(payload, {"type", "value"}, set(), f"token {name}")
    try:
        kind = TokenKind(payload["type"])
    except (ValueError, TypeError) as exc:
        raise OmniUxError("unsupported design token type") from exc
    value = payload["value"]
    if kind is TokenKind.COLOR:
        if not isinstance(value, str) or not _HEX_COLOR_RE.fullmatch(value):
            raise OmniUxError("color token must be #RRGGBB")
    elif kind in (TokenKind.LENGTH, TokenKind.FONT_SIZE):
        if type(value) is not int or value < 0 or value > 512:
            raise OmniUxError("numeric design token outside supported range")
        if kind is TokenKind.FONT_SIZE and value == 0:
            raise OmniUxError("font size must be positive")
    elif kind is TokenKind.FONT_FAMILY:
        if not isinstance(value, str) or not _FONT_RE.fullmatch(value):
            raise OmniUxError("unsafe font family token")
    return DesignToken(name=name, kind=kind, value=value)


def _parse_bounds(payload: Any) -> Bounds:
    _keys(payload, {"x", "y", "width", "height"}, set(), "bounds")
    values = (payload["x"], payload["y"], payload["width"], payload["height"])
    if any(type(value) is not int for value in values):
        raise OmniUxError("bounds must use integer coordinates")
    x, y, width, height = values
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        raise OmniUxError("bounds must be positive and non-negative positioned")
    if any(value > MAX_CANVAS for value in values):
        raise OmniUxError("bounds exceed supported canvas")
    return Bounds(x, y, width, height)


def _parse_node(payload: Any, token_map: Mapping[str, DesignToken], depth: int, count: list[int]) -> DesignNode:
    if depth > MAX_DEPTH:
        raise OmniUxError("design tree exceeds maximum depth")
    required = {"id", "kind", "name", "bounds", "styles", "children"}
    optional = {"text", "alt_text", "accessible_name", "heading_level", "layout"}
    _keys(payload, required, optional, "design node")
    count[0] += 1
    if count[0] > MAX_NODES:
        raise OmniUxError("design tree exceeds maximum node count")
    node_id = _valid_identifier(payload["id"], "node id")
    try:
        kind = NodeKind(payload["kind"])
    except (ValueError, TypeError) as exc:
        raise OmniUxError("unsupported design node kind") from exc
    name = _valid_text(payload["name"], "node name", 256)
    bounds = _parse_bounds(payload["bounds"])
    styles_payload = payload["styles"]
    allowed_styles = {"background", "foreground", "font_size", "font_family", "spacing", "radius"}
    if not isinstance(styles_payload, Mapping) or not set(styles_payload).issubset(allowed_styles):
        raise OmniUxError("unsupported or malformed node style")
    styles: dict[str, str] = {}
    style_types = {
        "background": TokenKind.COLOR,
        "foreground": TokenKind.COLOR,
        "font_size": TokenKind.FONT_SIZE,
        "font_family": TokenKind.FONT_FAMILY,
        "spacing": TokenKind.LENGTH,
        "radius": TokenKind.LENGTH,
    }
    for key, token_name in styles_payload.items():
        if not isinstance(token_name, str) or token_name not in token_map:
            raise OmniUxError("node references an unknown design token")
        if token_map[token_name].kind is not style_types[key]:
            raise OmniUxError("node style references an incompatible design token")
        styles[key] = token_name
    text = _valid_text(payload.get("text", ""), "node text", 4096)
    alt_text = _valid_text(payload.get("alt_text", ""), "image alt text", 512)
    accessible_name = _valid_text(payload.get("accessible_name", ""), "accessible name", 256)
    heading_level = payload.get("heading_level", 0)
    if kind is NodeKind.HEADING:
        if type(heading_level) is not int or not (1 <= heading_level <= 6):
            raise OmniUxError("heading node needs a level from 1 to 6")
    elif heading_level != 0:
        raise OmniUxError("heading level is allowed only on heading nodes")
    layout_payload = payload.get("layout")
    layout = None
    if layout_payload is not None:
        _keys(layout_payload, {"mode", "gap", "padding", "justify", "align", "stack_below"}, set(), "auto layout")
        try:
            layout_mode = LayoutMode(layout_payload["mode"])
        except (ValueError, TypeError) as exc:
            raise OmniUxError("unsupported Auto Layout mode") from exc
        if kind is not NodeKind.FRAME and layout_mode is not LayoutMode.NONE:
            raise OmniUxError("Auto Layout is supported only on frame nodes")
        gap, padding, stack_below = layout_payload["gap"], layout_payload["padding"], layout_payload["stack_below"]
        if any(type(value) is not int or value < 0 or value > 512 for value in (gap, padding)):
            raise OmniUxError("Auto Layout gap or padding outside supported range")
        if type(stack_below) is not int or not (320 <= stack_below <= 1920):
            raise OmniUxError("Auto Layout responsive breakpoint outside supported range")
        justify, align = layout_payload["justify"], layout_payload["align"]
        if justify not in {"START", "CENTER", "END", "SPACE_BETWEEN"} or align not in {"START", "CENTER", "END", "STRETCH"}:
            raise OmniUxError("unsupported Auto Layout alignment")
        layout = LayoutSpec(layout_mode, gap, padding, justify, align, stack_below)
    children_payload = payload["children"]
    if not isinstance(children_payload, list):
        raise OmniUxError("node children must be an array")
    if kind is not NodeKind.FRAME and children_payload:
        raise OmniUxError("only FRAME nodes may contain child nodes")
    children = tuple(_parse_node(child, token_map, depth + 1, count) for child in children_payload)
    return DesignNode(
        node_id=node_id,
        kind=kind,
        name=name,
        bounds=bounds,
        styles=styles,
        text=text,
        alt_text=alt_text,
        accessible_name=accessible_name,
        heading_level=heading_level,
        layout=layout,
        children=children,
    )


def walk_nodes(nodes: tuple[DesignNode, ...]) -> Iterator[DesignNode]:
    for node in nodes:
        yield node
        yield from walk_nodes(node.children)


def parse_design_document(raw_json: str | bytes, trusted_tenant: str, expected_file_id: str) -> DesignDocument:
    """Parse an untrusted Figma-shaped response against a trusted tenant context."""
    if isinstance(raw_json, bytes):
        raw = raw_json
        try:
            text = raw.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise OmniUxError("design document must be UTF-8") from exc
    elif isinstance(raw_json, str):
        text = raw_json
        raw = text.encode("utf-8")
    else:
        raise OmniUxError("design document must be text or bytes")
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise OmniUxError("design document exceeds byte limit")
    if not _ID_RE.fullmatch(trusted_tenant) or not _ID_RE.fullmatch(expected_file_id):
        raise OmniUxError("invalid trusted tenant or requested file identifier")
    try:
        payload = json.loads(text, object_pairs_hook=_reject_duplicate_pairs, parse_constant=_reject_constant)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise OmniUxError("design document is not valid JSON") from exc
    _keys(payload, {"schema_version", "tenant_id", "file_id", "revision", "name", "canvas_width", "canvas_height", "tokens", "nodes"}, set(), "design document")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
        raise OmniUxError("unsupported design document schema")
    tenant_id = _valid_identifier(payload["tenant_id"], "document tenant")
    file_id = _valid_identifier(payload["file_id"], "document file id")
    if tenant_id != trusted_tenant:
        raise OmniUxError("cross-tenant design document rejected")
    if file_id != expected_file_id:
        raise OmniUxError("Figma response file id does not match request")
    revision = payload["revision"]
    if type(revision) is not int or revision < 1:
        raise OmniUxError("design revision must be a positive integer")
    name = _valid_text(payload["name"], "document name", 256, allow_empty=False)
    canvas_width, canvas_height = payload["canvas_width"], payload["canvas_height"]
    if type(canvas_width) is not int or type(canvas_height) is not int:
        raise OmniUxError("canvas dimensions must be integers")
    if not (1 <= canvas_width <= MAX_CANVAS and 1 <= canvas_height <= MAX_CANVAS):
        raise OmniUxError("canvas dimensions outside supported range")
    tokens_payload = payload["tokens"]
    if not isinstance(tokens_payload, Mapping) or len(tokens_payload) > MAX_TOKENS:
        raise OmniUxError("invalid or excessive design token set")
    tokens = {name: _parse_token(name, value) for name, value in tokens_payload.items()}
    nodes_payload = payload["nodes"]
    if not isinstance(nodes_payload, list) or not nodes_payload:
        raise OmniUxError("design document must contain root nodes")
    count = [0]
    nodes = tuple(_parse_node(node, tokens, 1, count) for node in nodes_payload)
    node_ids = [node.node_id for node in walk_nodes(nodes)]
    if len(node_ids) != len(set(node_ids)):
        raise OmniUxError("duplicate design node id")
    return DesignDocument(
        tenant_id=tenant_id,
        file_id=file_id,
        revision=revision,
        name=name,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        tokens=tokens,
        nodes=nodes,
        source_sha256=hashlib.sha256(raw).hexdigest(),
    )


def color_rgb(value: str) -> tuple[int, int, int]:
    if not _HEX_COLOR_RE.fullmatch(value):
        raise OmniUxError("invalid color token")
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))  # type: ignore[return-value]


def _linear_channel(channel: int) -> float:
    value = channel / 255.0
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    red, green, blue = (_linear_channel(channel) for channel in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(foreground: str, background: str) -> float:
    first = relative_luminance(color_rgb(foreground))
    second = relative_luminance(color_rgb(background))
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def token_color(document: DesignDocument, token_name: str | None, fallback: str) -> str:
    if token_name is None:
        return fallback
    token = document.tokens[token_name]
    if token.kind is not TokenKind.COLOR or not isinstance(token.value, str):
        raise OmniUxError("requested token is not a color")
    return token.value
