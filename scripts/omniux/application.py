"""Use cases and bounded orchestration for the OCAF OmniUX stage."""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import hashlib
import json
from typing import Any

from .domain import (
    DesignDocument,
    DesignNode,
    Finding,
    NodeKind,
    OmniUxError,
    PixelDiff,
    PixelSnapshot,
    Viewport,
    parse_design_document,
    walk_nodes,
)
from .ports import ArtifactStore, DesignAuditor, DesignRefiner, DesignRenderer, FigmaSource, FrontendCompiler


class PipelineState(str, Enum):
    SUCCESS = "SUCCESS"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class PipelineReport:
    state: PipelineState
    simulation_status: str
    release_admission: str
    deployment_type: str
    tenant_id: str
    file_id: str
    revision: int
    target: str
    source_sha256: str
    artifact_sha256: str
    store_result: str
    findings: tuple[Finding, ...]
    snapshots: tuple[PixelSnapshot, ...]
    diffs: tuple[PixelDiff, ...]
    baseline_status: str
    refinement_rounds: int
    message: str


def _refine_node(
    node: DesignNode,
    canvas_width: int,
    canvas_height: int,
    actionable_ids: frozenset[str],
) -> DesignNode:
    children = tuple(
        _refine_node(child, canvas_width, canvas_height, actionable_ids)
        for child in node.children
    )
    bounds = node.bounds
    if node.node_id in actionable_ids and node.kind in (NodeKind.BUTTON, NodeKind.INPUT):
        width = max(bounds.width, min(44, max(1, canvas_width - bounds.x)))
        height = max(bounds.height, min(44, max(1, canvas_height - bounds.y)))
        bounds = replace(bounds, width=width, height=height)
    return replace(node, bounds=bounds, children=children)


class SafeTargetRefiner:
    """Only enlarges interactive hit targets; never rewrites design colors or copy."""

    def refine(self, document: DesignDocument, findings: tuple[Finding, ...]) -> DesignDocument:
        actionable = {finding.node_id for finding in findings if finding.code == "TARGET_TOO_SMALL"}
        if not actionable:
            return document
        nodes = tuple(
            _refine_node(node, document.canvas_width, document.canvas_height, frozenset(actionable))
            for node in document.nodes
        )
        return replace(document, nodes=nodes)


class OmniUxPipeline:
    """Design import -> typed code -> rendering -> accessibility/visual review.

    Figma/OAuth, browser and WASM infrastructure are represented by deterministic
    ports. The output is a simulation receipt; it cannot publish or grant tools.
    """

    MAX_VIEWPORTS = 5
    MAX_REFINE_ROUNDS = 3
    MAX_VISUAL_CHANGE_RATIO = 0.15

    def __init__(
        self,
        *,
        figma_source: FigmaSource,
        compiler: FrontendCompiler,
        renderer: DesignRenderer,
        auditor: DesignAuditor,
        store: ArtifactStore,
        refiner: DesignRefiner | None = None,
    ) -> None:
        self._figma_source = figma_source
        self._compiler = compiler
        self._renderer = renderer
        self._auditor = auditor
        self._store = store
        self._refiner = refiner or SafeTargetRefiner()

    def run(
        self,
        *,
        trusted_tenant: str,
        file_id: str,
        grant: object,
        now_unix: int,
        target: str,
        viewports: tuple[Viewport, ...],
        accept_baseline: bool = False,
        approve_baseline_replacement: bool = False,
        expected_baseline_hashes: dict[tuple[int, int], str] | None = None,
        max_refine_rounds: int = 1,
    ) -> PipelineReport:
        if not viewports or len(viewports) > self.MAX_VIEWPORTS or len(set(viewports)) != len(viewports):
            raise OmniUxError("invalid or duplicate viewport set")
        for viewport in viewports:
            viewport.validate()
        if type(max_refine_rounds) is not int or not (0 <= max_refine_rounds <= self.MAX_REFINE_ROUNDS):
            raise OmniUxError("refinement budget is outside supported bounds")
        try:
            raw = self._figma_source.fetch_design(
                trusted_tenant=trusted_tenant,
                file_id=file_id,
                grant=grant,
                now_unix=now_unix,
            )
            document = parse_design_document(raw, trusted_tenant, file_id)
        except (TimeoutError, ConnectionError) as exc:
            return self._error_report(trusted_tenant, file_id, target, "Figma source unavailable in deterministic simulation.")
        except (OmniUxError, TypeError, ValueError) as exc:
            return self._error_report(trusted_tenant, file_id, target, str(exc))

        findings: tuple[Finding, ...] = ()
        refinement_rounds = 0
        for round_index in range(max_refine_rounds + 1):
            findings = tuple(self._auditor.audit(document, viewports))
            if round_index == max_refine_rounds or not any(f.code == "TARGET_TOO_SMALL" for f in findings):
                break
            refined = self._refiner.refine(document, findings)
            if refined == document:
                break
            document = refined
            refinement_rounds += 1

        try:
            frontend = self._compiler.compile(document, target)
            snapshots = tuple(self._renderer.render(document, viewport) for viewport in viewports)
        except (OmniUxError, ValueError, TypeError) as exc:
            return self._error_report(trusted_tenant, file_id, target, str(exc), document)

        final_findings = list(findings)
        diffs: list[PixelDiff] = []
        baseline_statuses: list[str] = []
        for snapshot in snapshots:
            try:
                baseline = self._store.load_baseline(trusted_tenant, file_id, snapshot.viewport)
                if baseline is None:
                    if accept_baseline:
                        baseline_statuses.append(self._store.save_baseline(trusted_tenant, file_id, snapshot))
                    else:
                        baseline_statuses.append("MISSING")
                        final_findings.append(Finding(
                            "VISUAL_BASELINE_MISSING", "WARNING", "root",
                            f"No accepted visual baseline for {snapshot.viewport.width}x{snapshot.viewport.height}.",
                        ))
                    continue
                diff = diff_snapshots(baseline, snapshot)
                diffs.append(diff)
                baseline_statuses.append("EXISTING")
                if diff.changed_ratio > self.MAX_VISUAL_CHANGE_RATIO:
                    baseline_key = (snapshot.viewport.width, snapshot.viewport.height)
                    expected = (expected_baseline_hashes or {}).get(baseline_key)
                    if approve_baseline_replacement and expected == baseline.sha256:
                        self._store.replace_baseline(trusted_tenant, file_id, snapshot, expected)
                        baseline_statuses[-1] = "REPLACED"
                    else:
                        final_findings.append(Finding(
                            "VISUAL_REGRESSION", "ERROR", "root",
                            f"Visual pixel diff {diff.changed_ratio:.4f} exceeds {self.MAX_VISUAL_CHANGE_RATIO:.2f}; baseline replacement requires explicit approval and expected SHA-256.",
                        ))
            except OmniUxError as exc:
                baseline_statuses.append("ERROR")
                final_findings.append(Finding("BASELINE_STORE_ERROR", "ERROR", "root", str(exc)[:256]))

        payload = {
            "schema_version": 1,
            "tenant_id": trusted_tenant,
            "file_id": file_id,
            "revision": document.revision,
            "source_sha256": document.source_sha256,
            "target": target,
            "source_sha256_generated": frontend.source_sha256,
            "css_sha256": frontend.css_sha256,
            "cst_sha256": frontend.cst_sha256,
            "build_status": frontend.build_status,
            "snapshot_sha256": [snapshot.sha256 for snapshot in snapshots],
            "findings": [finding.__dict__ if hasattr(finding, "__dict__") else {
                "code": finding.code, "severity": finding.severity,
                "node_id": finding.node_id, "message": finding.message,
            } for finding in final_findings],
            "refinement_rounds": refinement_rounds,
            "release_admission": "DENY_EXTERNAL_RELEASE",
            "deployment_type": "simulation_only",
        }
        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        artifact_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        try:
            store_result = self._store.save_artifact(
                trusted_tenant,
                file_id,
                document.revision,
                target,
                artifact_sha256,
                document.source_sha256,
                payload_json,
            )
        except OmniUxError as exc:
            return self._error_report(trusted_tenant, file_id, target, str(exc), document)
        baseline_status = "ACCEPTED" if baseline_statuses and all(status not in {"MISSING", "ERROR"} for status in baseline_statuses) else "PENDING"
        has_errors = any(finding.severity == "ERROR" for finding in final_findings)
        simulation_status = "PASS" if not has_errors and baseline_status == "ACCEPTED" else "BLOCKED"
        state = PipelineState.SUCCESS if simulation_status == "PASS" else PipelineState.BLOCKED
        return PipelineReport(
            state=state,
            simulation_status=simulation_status,
            release_admission="DENY_EXTERNAL_RELEASE",
            deployment_type="simulation_only",
            tenant_id=trusted_tenant,
            file_id=file_id,
            revision=document.revision,
            target=target,
            source_sha256=document.source_sha256,
            artifact_sha256=artifact_sha256,
            store_result=store_result,
            findings=tuple(final_findings),
            snapshots=snapshots,
            diffs=tuple(diffs),
            baseline_status=baseline_status,
            refinement_rounds=refinement_rounds,
            message="Simulation passed for the recorded scope." if simulation_status == "PASS" else "Simulation blocked; inspect findings and accepted baselines.",
        )

    @staticmethod
    def _error_report(tenant: str, file_id: str, target: str, message: str, document: DesignDocument | None = None) -> PipelineReport:
        return PipelineReport(
            state=PipelineState.ERROR,
            simulation_status="FAIL",
            release_admission="DENY",
            deployment_type="simulation_only",
            tenant_id=tenant,
            file_id=file_id,
            revision=document.revision if document else 0,
            target=target,
            source_sha256=document.source_sha256 if document else "",
            artifact_sha256="",
            store_result="NOT_WRITTEN",
            findings=(Finding("PIPELINE_ERROR", "ERROR", "root", message[:512]),),
            snapshots=(),
            diffs=(),
            baseline_status="NOT_CHECKED",
            refinement_rounds=0,
            message=message[:512],
        )


def diff_snapshots(baseline: PixelSnapshot, current: PixelSnapshot) -> PixelDiff:
    baseline.viewport.validate()
    current.viewport.validate()
    expected_bytes = baseline.viewport.width * baseline.viewport.height * 3
    if (
        baseline.viewport != current.viewport
        or len(baseline.rgb) != expected_bytes
        or len(current.rgb) != expected_bytes
    ):
        raise OmniUxError("visual snapshots have incompatible dimensions or byte lengths")
    if hashlib.sha256(baseline.rgb).hexdigest() != baseline.sha256:
        raise OmniUxError("baseline pixel bytes failed digest validation")
    if hashlib.sha256(current.rgb).hexdigest() != current.sha256:
        raise OmniUxError("current pixel bytes failed digest validation")
    changed = 0
    for index in range(0, len(baseline.rgb), 3):
        if baseline.rgb[index:index + 3] != current.rgb[index:index + 3]:
            changed += 1
    total = baseline.viewport.width * baseline.viewport.height
    return PixelDiff(
        viewport=baseline.viewport,
        changed_pixels=changed,
        total_pixels=total,
        changed_ratio=changed / total,
        baseline_sha256=baseline.sha256,
        current_sha256=current.sha256,
    )
