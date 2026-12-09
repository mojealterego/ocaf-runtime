"""Authorized, fixture-driven OmniWeb/OmniScrape engineering simulation.

No real browser/network access, anti-bot bypass, credential harvesting or
unapproved deployment is implemented. All external boundaries are injected.
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
import hashlib
import hmac
import ipaddress
import json
import re
import threading
from typing import Any
from urllib.parse import urlparse


class OmniWebError(ValueError):
    """Navigation, extraction, provenance or deployment policy denied."""


@dataclass(frozen=True)
class NavigationPolicy:
    tenant_id: str
    allowed_hosts: tuple[str, ...]
    pinned_host_ips: tuple[tuple[str, str], ...]
    max_requests: int
    terms_accepted: bool
    user_consented: bool
    robots_allowed: bool
    policy_revision: str


@dataclass(frozen=True)
class PageFixture:
    status_code: int
    html: str
    resolved_ip: str
    redirect_url: str | None = None


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        raise OmniWebError(f"invalid {field}")
    return value


def _sha(value: str, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise OmniWebError(f"{field} must be a SHA-256 digest")
    return value


def _host(url: str) -> str:
    if not isinstance(url, str) or len(url) > 4096 or any(ord(char) < 32 for char in url):
        raise OmniWebError("URL is invalid or too long")
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as exc:
        raise OmniWebError("URL authority or port is malformed") from exc
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise OmniWebError("only credential-free HTTPS URLs are permitted")
    if port not in (None, 443) or parsed.fragment:
        raise OmniWebError("non-default ports and URL fragments are denied")
    host = parsed.hostname.lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise OmniWebError("IP-literal navigation is denied; use an allowlisted hostname")
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise OmniWebError("hostname is not a valid public DNS name")
    return host


def validate_navigation(url: str, policy: NavigationPolicy, resolved_ip: str,
                        redirect_url: str | None = None) -> str:
    _identifier(policy.tenant_id, "tenant_id")
    _identifier(policy.policy_revision, "policy_revision")
    host = _host(url)
    if not isinstance(policy.allowed_hosts, tuple) or not all(isinstance(item, str) for item in policy.allowed_hosts):
        raise OmniWebError("tenant host allowlist must be a tuple of hostnames")
    if not isinstance(policy.pinned_host_ips, tuple) or not all(
        isinstance(item, tuple) and len(item) == 2 and all(isinstance(part, str) for part in item)
        for item in policy.pinned_host_ips
    ):
        raise OmniWebError("tenant DNS pins must be a tuple of host/address pairs")
    allowed = {item.lower().rstrip(".") for item in policy.allowed_hosts}
    if host not in allowed:
        raise OmniWebError("host is not on the tenant allowlist")
    if policy.terms_accepted is not True or policy.user_consented is not True or policy.robots_allowed is not True:
        raise OmniWebError("terms, user consent and robots permission are required")
    if isinstance(policy.max_requests, bool) or not isinstance(policy.max_requests, int) or not 1 <= policy.max_requests <= 1000:
        raise OmniWebError("request budget outside 1..1000")
    pinned = {name.lower().rstrip("."): value for name, value in policy.pinned_host_ips}
    if host not in pinned:
        raise OmniWebError("no pinned DNS address for allowlisted host")
    try:
        resolved = ipaddress.ip_address(resolved_ip)
        expected = ipaddress.ip_address(pinned[host])
    except ValueError as exc:
        raise OmniWebError("invalid pinned or resolved IP address") from exc
    if not resolved.is_global or resolved != expected:
        raise OmniWebError("private, reserved or rebound DNS destination denied")
    if redirect_url is not None:
        raise OmniWebError("redirects are denied; each destination needs separate authorization")
    return host


class _SemanticHtml(HTMLParser):
    """Extract inert visible text and declared fields; never executes page content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._blocked = 0
        self._capture: list[tuple[str, list[str]]] = []
        self._field_capture: list[tuple[str, str, list[str]]] = []
        self.headings: list[str] = []
        self.paragraphs: list[str] = []
        self.links: list[str] = []
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag in {"script", "style", "template", "noscript", "iframe", "object"}:
            self._blocked += 1
            return
        if self._blocked:
            return
        if tag in {"h1", "h2", "h3", "p"}:
            self._capture.append((tag, []))
        field = attr.get("data-ocaf-field")
        if field is not None:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", field):
                raise OmniWebError("invalid semantic field name")
            if field in self.fields or any(name == field for _, name, _ in self._field_capture):
                raise OmniWebError("duplicate semantic field")
            self._field_capture.append((tag, field, []))
        if tag == "a":
            href = attr.get("href")
            if isinstance(href, str) and href and len(href) <= 2048:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "template", "noscript", "iframe", "object"}:
            self._blocked = max(0, self._blocked - 1)
            return
        if self._blocked:
            return
        if tag in {"h1", "h2", "h3", "p"}:
            for index in range(len(self._capture) - 1, -1, -1):
                item_tag, parts = self._capture[index]
                if item_tag == tag:
                    text = " ".join(" ".join(parts).split())
                    if text:
                        (self.headings if tag.startswith("h") else self.paragraphs).append(text)
                    del self._capture[index]
                    break
        if self._field_capture and self._field_capture[-1][0] == tag:
            _, field, parts = self._field_capture.pop()
            text = " ".join(" ".join(parts).split())
            self.fields[field] = text

    def handle_data(self, data: str) -> None:
        if self._blocked:
            return
        for _, parts in self._capture:
            parts.append(data)
        for _, _, parts in self._field_capture:
            parts.append(data)


def _validate_schema(schema: dict[str, Any]) -> tuple[dict[str, str], tuple[str, ...]]:
    if not isinstance(schema, dict) or set(schema) != {"type", "properties", "required", "additionalProperties"}:
        raise OmniWebError("only strict object schemas are supported")
    if schema["type"] != "object" or schema["additionalProperties"] is not False:
        raise OmniWebError("schema must be a closed object")
    properties = schema["properties"]
    required = schema["required"]
    if not isinstance(properties, dict) or not 1 <= len(properties) <= 64:
        raise OmniWebError("schema properties outside 1..64")
    if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
        raise OmniWebError("required must be a string array")
    result: dict[str, str] = {}
    for key, definition in properties.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key) or not isinstance(definition, dict):
            raise OmniWebError("invalid schema property")
        if set(definition) != {"type"} or definition["type"] not in {"string", "integer", "number", "boolean"}:
            raise OmniWebError("unsupported schema field definition")
        result[key] = definition["type"]
    if len(set(required)) != len(required) or any(item not in result for item in required):
        raise OmniWebError("required fields must be unique declared properties")
    return result, tuple(required)


def extract_semantic_page(html: str, schema: dict[str, Any], source_url: str,
                          response_status: int = 200) -> dict[str, Any]:
    properties, required = _validate_schema(schema)
    if response_status != 200:
        raise OmniWebError("only successful authorized fixture responses are extractable")
    if not isinstance(html, str) or not 0 < len(html.encode("utf-8")) <= 2 * 1024 * 1024:
        raise OmniWebError("HTML fixture outside size limit")
    lowered = html.lower()
    if any(marker in lowered for marker in ("captcha", "cloudflare challenge", "turnstile-widget", "datadome")):
        raise OmniWebError("anti-bot challenge detected; bypass is prohibited")
    parser = _SemanticHtml()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError) as exc:
        raise OmniWebError("malformed semantic HTML") from exc
    unknown = set(parser.fields) - set(properties)
    if unknown:
        raise OmniWebError("page supplied undeclared semantic fields")
    missing = set(required) - set(parser.fields)
    if missing:
        raise OmniWebError("required semantic fields are missing")
    output: dict[str, Any] = {}
    for name, value in parser.fields.items():
        kind = properties[name]
        if kind == "string":
            output[name] = value
        elif kind == "integer":
            if not re.fullmatch(r"-?(?:0|[1-9]\d*)", value):
                raise OmniWebError("invalid integer field: " + name)
            output[name] = int(value)
        elif kind == "number":
            if not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", value):
                raise OmniWebError("invalid numeric field: " + name)
            output[name] = float(value)
        elif kind == "boolean":
            if value.lower() not in {"true", "false"}:
                raise OmniWebError("invalid boolean field: " + name)
            output[name] = value.lower() == "true"
    page_text = "\n\n".join(parser.headings + parser.paragraphs)
    markdown = page_text[:32768]
    schema_sha = hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    html_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
    provenance = {
        "source_url": source_url,
        "source_host": _host(source_url),
        "response_status": response_status,
        "html_sha256": html_sha,
        "schema_sha256": schema_sha,
        "extraction_method": "declared_data_ocaf_field_and_semantic_text",
        "untrusted_page_content": True,
    }
    return {"status": "PASS", "data": output, "markdown": markdown, "provenance": provenance}


class OmniWebSimulator:
    """Tenant-isolated navigation/extraction fixtures with rate limiting and replay."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._usage: dict[str, int] = {}
        self._records: dict[tuple[str, str], dict[str, Any]] = {}

    def run(self, idempotency_key: str, url: str, policy: NavigationPolicy,
            fixture: PageFixture, schema: dict[str, Any]) -> dict[str, Any]:
        _identifier(idempotency_key, "idempotency_key")
        host = validate_navigation(url, policy, fixture.resolved_ip, fixture.redirect_url)
        if isinstance(fixture.status_code, bool) or not isinstance(fixture.status_code, int):
            raise OmniWebError("fixture status code must be an integer")
        if fixture.status_code in {401, 403, 429}:
            raise OmniWebError("source denied or rate-limited; automatic circumvention is prohibited")
        if fixture.status_code != 200:
            raise OmniWebError("fixture response status is not accepted")
        key = (policy.tenant_id, idempotency_key)
        with self._lock:
            existing = self._records.get(key)
            if existing is not None:
                schema_digest = hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                if (existing["url"] != url
                        or existing["html_sha256"] != hashlib.sha256(fixture.html.encode()).hexdigest()
                        or existing["schema_sha256"] != schema_digest
                        or existing["policy_revision"] != policy.policy_revision
                        or existing["resolved_ip"] != fixture.resolved_ip):
                    raise OmniWebError("idempotency key reused with conflicting source, schema or policy")
                return json.loads(json.dumps(existing["result"]))
            used = self._usage.get(policy.tenant_id, 0)
            if used >= policy.max_requests:
                raise OmniWebError("tenant navigation rate limit exceeded")
            if len(self._records) >= 10000:
                raise OmniWebError("global fixture evidence capacity reached")
            extracted = extract_semantic_page(fixture.html, schema, url, fixture.status_code)
            self._usage[policy.tenant_id] = used + 1
            record = {
                "url": url,
                "html_sha256": extracted["provenance"]["html_sha256"],
                "schema_sha256": extracted["provenance"]["schema_sha256"],
                "policy_revision": policy.policy_revision,
                "resolved_ip": fixture.resolved_ip,
                "result": {
                    "stage_id": "0.60", "component": "OmniWeb", "status": "PASS",
                    "tenant_id": policy.tenant_id, "host": host,
                    "extraction": extracted, "policy_revision": policy.policy_revision,
                    "deployment_type": "simulation_only", "network_fetch_performed": False,
                    "anti_bot_bypass": False, "production_approved": False,
                    "external_release": "DENY",
                },
            }
            self._records[key] = record
            return json.loads(json.dumps(record["result"]))

    def usage(self, tenant_id: str) -> int:
        """Return the committed fixture-request count for one tenant."""
        _identifier(tenant_id, "tenant_id")
        with self._lock:
            return self._usage.get(tenant_id, 0)


def generate_static_site(title: str, content: str, api_payload: dict[str, Any]) -> dict[str, Any]:
    """Generate an escaped static HTML/JSON bundle; no JS, shell or live deploy."""
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise OmniWebError("site title outside bounds")
    if not isinstance(content, str) or len(content) > 32768:
        raise OmniWebError("site content outside bounds")
    if not isinstance(api_payload, dict) or len(api_payload) > 128:
        raise OmniWebError("API payload must be a bounded object")
    try:
        api = json.dumps(api_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise OmniWebError("API payload must be canonical JSON data") from exc
    if len(api.encode("utf-8")) > 1024 * 1024:
        raise OmniWebError("API payload exceeds one MiB")
    page = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'self'\">"
        f"<title>{escape(title)}</title></head><body><main><h1>{escape(title)}</h1>"
        f"<p>{escape(content)}</p></main></body></html>"
    )
    bundle_digest = hashlib.sha256((page + "\n" + api).encode("utf-8")).hexdigest()
    return {"status": "PASS", "artifact_kind": "STATIC_SITE_SIMULATION_BUNDLE",
            "html": page, "api_json": api, "sha256": bundle_digest,
            "script_tags": 0, "deployment_performed": False, "external_release": "DENY"}


def sign_simulated_artifact(bundle: dict[str, Any], signing_key: bytes,
                            approved_by: str | None, allowed_host: str) -> dict[str, Any]:
    """Create a fixture HMAC receipt only after human approval; no actual deployment."""
    if not isinstance(bundle, dict):
        raise OmniWebError("site bundle must be an object")
    if not isinstance(signing_key, bytes) or len(signing_key) < 32:
        raise OmniWebError("simulation signing key must contain at least 32 bytes")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise OmniWebError("explicit deployment review approval is required")
    if not isinstance(allowed_host, str) or not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}", allowed_host):
        raise OmniWebError("deployment host must be a normalized DNS hostname")
    digest = _sha(bundle.get("sha256"), "bundle digest")
    signature = hmac.new(signing_key, digest.encode("ascii"), hashlib.sha256).hexdigest()
    return {"status": "PASS", "artifact_sha256": digest, "signature_hmac_sha256": signature,
            "approved_by": approved_by, "target_host": allowed_host,
            "signature_kind": "SIMULATION_HMAC_NOT_CODE_SIGNING",
            "deployment_performed": False, "production_approved": False,
            "external_release": "DENY"}
