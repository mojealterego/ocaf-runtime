"""Application ports for the OCAF OmniUX bounded workflow."""
from __future__ import annotations

from typing import Protocol

from .domain import DesignDocument, PixelSnapshot, Viewport


class FigmaSource(Protocol):
    def fetch_design(
        self,
        *,
        trusted_tenant: str,
        file_id: str,
        grant: object,
        now_unix: int,
    ) -> str | bytes: ...


class FrontendCompiler(Protocol):
    def compile(self, document: DesignDocument, target: str) -> object: ...


class DesignRenderer(Protocol):
    def render(self, document: DesignDocument, viewport: Viewport) -> PixelSnapshot: ...


class DesignAuditor(Protocol):
    def audit(self, document: DesignDocument, viewports: tuple[Viewport, ...]) -> tuple[object, ...]: ...


class ArtifactStore(Protocol):
    def load_baseline(self, tenant_id: str, file_id: str, viewport: Viewport) -> PixelSnapshot | None: ...
    def save_baseline(self, tenant_id: str, file_id: str, snapshot: PixelSnapshot) -> str: ...
    def replace_baseline(self, tenant_id: str, file_id: str, snapshot: PixelSnapshot, expected_sha256: str) -> str: ...
    def save_artifact(
        self,
        tenant_id: str,
        file_id: str,
        revision: int,
        target: str,
        artifact_sha256: str,
        source_sha256: str,
        payload_json: str,
    ) -> str: ...


class DesignRefiner(Protocol):
    def refine(self, document: DesignDocument, findings: tuple[object, ...]) -> DesignDocument: ...
