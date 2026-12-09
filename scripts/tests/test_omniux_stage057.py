"""Executable Stage 0.57 OmniUX contract tests (offline deterministic simulation)."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from omniux import (  # noqa: E402
    AccessibilityAuditor,
    ConnectorFailure,
    FigmaGrant,
    FixtureFigmaConnector,
    FrontendCstGenerator,
    OmniUxError,
    OmniUxPipeline,
    PipelineState,
    SafeTargetRefiner,
    SoftwarePixelRenderer,
    SqliteOmniUxStore,
    Viewport,
)
from omniux.application import diff_snapshots  # noqa: E402
from omniux.roadmap_status import readme_status_label  # noqa: E402
from omniux.domain import PixelSnapshot, parse_design_document  # noqa: E402


TOKEN = "fixture-oauth-token-stage057"
TENANT = "tenant_alpha"
FILE_ID = "figma_file_57"
VIEWPORTS = (Viewport(320, 640), Viewport(768, 1024), Viewport(1440, 900))


def valid_document(revision: int = 1, *, surface: str = "#ffffff", button_width: int = 32) -> dict:
    return {
        "schema_version": 1,
        "tenant_id": TENANT,
        "file_id": FILE_ID,
        "revision": revision,
        "name": "OmniUX acceptance fixture",
        "canvas_width": 1440,
        "canvas_height": 900,
        "tokens": {
            "color.surface": {"type": "color", "value": surface},
            "color.ink": {"type": "color", "value": "#111111"},
            "color.primary": {"type": "color", "value": "#0055aa"},
            "font.body": {"type": "font_size", "value": 16},
            "space.medium": {"type": "length", "value": 16},
            "radius.medium": {"type": "length", "value": 8},
        },
        "nodes": [
            {
                "id": "root-frame",
                "kind": "FRAME",
                "name": "Main content",
                "bounds": {"x": 0, "y": 0, "width": 1440, "height": 900},
                "styles": {"background": "color.surface"},
                "layout": {
                    "mode": "HORIZONTAL", "gap": 16, "padding": 24,
                    "justify": "START", "align": "CENTER", "stack_below": 640,
                },
                "children": [
                    {
                        "id": "title",
                        "kind": "HEADING",
                        "name": "Page title",
                        "heading_level": 1,
                        "text": "<script>alert(1)</script>",
                        "bounds": {"x": 24, "y": 24, "width": 520, "height": 64},
                        "styles": {
                            "foreground": "color.ink",
                            "background": "color.surface",
                            "font_size": "font.body",
                        },
                        "children": [],
                    },
                    {
                        "id": "primary-button",
                        "kind": "BUTTON",
                        "name": "Continue",
                        "text": "Continue",
                        "accessible_name": "Continue",
                        "bounds": {"x": 24, "y": 112, "width": button_width, "height": 30},
                        "styles": {
                            "background": "color.primary",
                            "foreground": "color.surface",
                            "font_size": "font.body",
                            "radius": "radius.medium",
                        },
                        "children": [],
                    },
                    {
                        "id": "search-input",
                        "kind": "INPUT",
                        "name": "Search field",
                        "accessible_name": "Search",
                        "bounds": {"x": 24, "y": 176, "width": 240, "height": 48},
                        "styles": {
                            "background": "color.surface",
                            "foreground": "color.ink",
                            "spacing": "space.medium",
                        },
                        "children": [],
                    },
                    {
                        "id": "brand-image",
                        "kind": "IMAGE",
                        "name": "Brand icon",
                        "alt_text": "Blue geometric brand icon",
                        "bounds": {"x": 24, "y": 248, "width": 64, "height": 64},
                        "styles": {"background": "color.primary"},
                        "children": [],
                    },
                ],
            }
        ],
    }


def raw_document(**kwargs) -> str:
    return json.dumps(valid_document(**kwargs), separators=(",", ":"), ensure_ascii=False)


def grant(
    tenant: str = TENANT,
    *,
    access_token: str = TOKEN,
    scopes: frozenset[str] = frozenset({"file_content:read"}),
    expires_at: int = 10_000,
) -> FigmaGrant:
    return FigmaGrant(tenant, "figma-client-fixture", scopes, expires_at, access_token)


def pipeline_for(raw: str, *, store: SqliteOmniUxStore | None = None, failure=ConnectorFailure.NONE) -> tuple[OmniUxPipeline, SqliteOmniUxStore, FixtureFigmaConnector]:
    artifact_store = store or SqliteOmniUxStore()
    connector = FixtureFigmaConnector(
        {(TENANT, FILE_ID): raw},
        expected_access_token=TOKEN,
        failure=failure,
    )
    pipeline = OmniUxPipeline(
        figma_source=connector,
        compiler=FrontendCstGenerator(),
        renderer=SoftwarePixelRenderer(),
        auditor=AccessibilityAuditor(),
        store=artifact_store,
    )
    return pipeline, artifact_store, connector


class Stage057DomainTests(unittest.TestCase):
    def test_strict_design_document_is_tenant_bound_and_sha_pinned(self):
        raw = raw_document()
        doc = parse_design_document(raw, TENANT, FILE_ID)
        self.assertEqual(doc.revision, 1)
        self.assertEqual(doc.tenant_id, TENANT)
        self.assertEqual(doc.source_sha256, hashlib.sha256(raw.encode()).hexdigest())

    def test_rejects_cross_tenant_and_wrong_file_response(self):
        raw = raw_document()
        with self.assertRaises(OmniUxError):
            parse_design_document(raw, "tenant_beta", FILE_ID)
        with self.assertRaises(OmniUxError):
            parse_design_document(raw, TENANT, "another_file")

    def test_rejects_duplicate_json_keys_and_unknown_fields(self):
        with self.assertRaises(OmniUxError):
            parse_design_document('{"schema_version":1,"schema_version":1}', TENANT, FILE_ID)
        doc = valid_document()
        doc["untrusted_extra"] = True
        with self.assertRaises(OmniUxError):
            parse_design_document(json.dumps(doc), TENANT, FILE_ID)

    def test_rejects_invalid_colors_numeric_tokens_and_font_injection(self):
        for mutate in (
            lambda doc: doc["tokens"].__setitem__("color.surface", {"type": "color", "value": "red;display:none"}),
            lambda doc: doc["tokens"].__setitem__("font.body", {"type": "font_size", "value": True}),
            lambda doc: doc["tokens"].__setitem__("font.inject", {"type": "font_family", "value": "Inter; background: url(x)"}),
        ):
            doc = valid_document()
            mutate(doc)
            with self.subTest(mutation=mutate):
                with self.assertRaises(OmniUxError):
                    parse_design_document(json.dumps(doc), TENANT, FILE_ID)

    def test_rejects_duplicate_node_ids_and_excessive_depth(self):
        doc = valid_document()
        doc["nodes"][0]["children"].append(copy.deepcopy(doc["nodes"][0]["children"][0]))
        with self.assertRaises(OmniUxError):
            parse_design_document(json.dumps(doc), TENANT, FILE_ID)
        deep = valid_document()
        non_frame_children = valid_document()
        non_frame_children["nodes"][0]["children"][0]["children"] = [{
            "id": "invalid-child", "kind": "TEXT", "name": "invalid",
            "bounds": {"x": 0, "y": 0, "width": 1, "height": 1},
            "styles": {}, "children": [],
        }]
        with self.assertRaises(OmniUxError):
            parse_design_document(json.dumps(non_frame_children), TENANT, FILE_ID)
        node = deep["nodes"][0]
        for index in range(18):
            child = {
                "id": f"nested-{index}", "kind": "FRAME", "name": "nested",
                "bounds": {"x": 0, "y": 0, "width": 1, "height": 1},
                "styles": {}, "children": [],
            }
            node["children"].append(child)
            node = child
        with self.assertRaises(OmniUxError):
            parse_design_document(json.dumps(deep), TENANT, FILE_ID)

    def test_rejects_oversized_document_and_non_integer_bounds(self):
        with self.assertRaises(OmniUxError):
            parse_design_document(" " * (256 * 1024 + 1), TENANT, FILE_ID)
        doc = valid_document()
        doc["nodes"][0]["bounds"]["width"] = 1.5
        with self.assertRaises(OmniUxError):
            parse_design_document(json.dumps(doc), TENANT, FILE_ID)

    def test_bytes_parser_rejects_invalid_utf8_and_non_finite_numbers(self):
        with self.assertRaises(OmniUxError):
            parse_design_document(b"\xff", TENANT, FILE_ID)
        malformed = raw_document().replace('"revision":1', '"revision":NaN')
        with self.assertRaises(OmniUxError):
            parse_design_document(malformed, TENANT, FILE_ID)

    def test_wcag_contrast_calculation_uses_real_token_values(self):
        doc = parse_design_document(raw_document(), TENANT, FILE_ID)
        ratio = __import__("omniux.domain", fromlist=["contrast_ratio"]).contrast_ratio(
            doc.tokens["color.ink"].value, doc.tokens["color.surface"].value
        )
        self.assertGreater(ratio, 15.0)

    def test_simulation_acceptance_has_a_distinct_readme_status_label(self):
        self.assertEqual(
            readme_status_label("PRODUCTION_ACCEPTED_SIMULATION", "main"),
            "ZROBIONE — ODBIÓR SYMULACYJNY",
        )
        self.assertIsNone(readme_status_label("PLANNED_OR_UNVERIFIED", "main"))
        self.assertIsNone(readme_status_label("PRODUCTION_ACCEPTED_SIMULATION", "product"))


class Stage057ConnectorAndCompilerTests(unittest.TestCase):
    def test_oauth_grant_redacts_token_in_debug_representation(self):
        repr_value = repr(grant())
        self.assertIn("[REDACTED]", repr_value)
        self.assertNotIn(TOKEN, repr_value)

    def test_connector_requires_scope_tenant_expiry_and_valid_token(self):
        connector = FixtureFigmaConnector({(TENANT, FILE_ID): raw_document()}, expected_access_token=TOKEN)
        self.assertEqual(connector.fetch_design(trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100), raw_document())
        for bad_grant, now in (
            (grant(tenant="tenant_beta"), 100),
            (grant(scopes=frozenset()), 100),
            (grant(expires_at=99), 100),
            (grant(access_token="wrong-token-value-123"), 100),
        ):
            with self.subTest(grant=bad_grant, now=now):
                with self.assertRaises(OmniUxError):
                    connector.fetch_design(trusted_tenant=TENANT, file_id=FILE_ID, grant=bad_grant, now_unix=now)

    def test_compiler_generates_three_safe_deterministic_targets(self):
        doc = parse_design_document(raw_document(), TENANT, FILE_ID)
        compiler = FrontendCstGenerator()
        for target in ("react", "svelte", "yew"):
            artifact = compiler.compile(doc, target)
            with self.subTest(target=target):
                self.assertEqual(artifact.target, target)
                self.assertEqual(artifact.build_status, "SIMULATED_TYPED_CST_BUILD_PASS")
                self.assertEqual(len(artifact.source_sha256), 64)
                self.assertIn("aria-label", artifact.markup)
                self.assertIn("&lt;script&gt;", artifact.markup)
                if target != "yew":
                    self.assertNotIn("<script>alert(1)</script>", artifact.source)
                else:
                    self.assertIn('yew::html!', artifact.source)
                    self.assertIn('{ "<script>alert(1)</script>" }', artifact.source)
                self.assertIn("min-width: 44px", artifact.css)
                self.assertIn("display: flex", artifact.css)
                self.assertIn("@media (max-width: 640px)", artifact.css)
                self.assertEqual(artifact, compiler.compile(doc, target))

    def test_generated_react_source_typechecks_with_local_tsc_when_available(self):
        tsc = shutil.which("tsc")
        if tsc is None:
            self.skipTest("TypeScript compiler is not installed; typed IR/markup checks remain active")
        document = parse_design_document(raw_document(), TENANT, FILE_ID)
        artifact = FrontendCstGenerator().compile(document, "react")
        with tempfile.TemporaryDirectory(prefix="ocaf-omniux-tsc-") as temporary:
            root = Path(temporary)
            (root / "generated.tsx").write_text(artifact.source, encoding="utf-8")
            (root / "react.d.ts").write_text(
                'declare module "react" { const React: unknown; export default React; }\n'
                'declare namespace JSX { interface IntrinsicElements { [name: string]: Record<string, unknown>; } }\n',
                encoding="utf-8",
            )
            result = subprocess.run(
                [tsc, "--noEmit", "--strict", "--skipLibCheck", "--jsx", "react",
                 "--allowSyntheticDefaultImports", "--target", "ES2020", "--module", "commonjs",
                 "generated.tsx", "react.d.ts"],
                cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace"))

    def test_compiler_rejects_unknown_target_and_emits_no_dynamic_execution(self):
        doc = parse_design_document(raw_document(), TENANT, FILE_ID)
        compiler = FrontendCstGenerator()
        with self.assertRaises(OmniUxError):
            compiler.compile(doc, "angular")
        hostile = valid_document()
        hostile["nodes"][0]["children"][0]["text"] = "onerror= alert(1)"
        artifact = compiler.compile(parse_design_document(json.dumps(hostile), TENANT, FILE_ID), "react")
        self.assertIn("onerror= alert(1)", artifact.source)
        self.assertNotIn("onerror=\"", artifact.source)

    def test_accessibility_auditor_finds_contrast_alt_label_heading_and_target_issues(self):
        doc = valid_document(button_width=32)
        doc["tokens"]["color.ink"]["value"] = "#888888"
        image = doc["nodes"][0]["children"][3]
        image["alt_text"] = ""
        button = doc["nodes"][0]["children"][1]
        button["text"] = ""
        button["accessible_name"] = ""
        field = doc["nodes"][0]["children"][2]
        field["accessible_name"] = ""
        heading = doc["nodes"][0]["children"][0]
        heading["heading_level"] = 3
        findings = AccessibilityAuditor().audit(
            parse_design_document(json.dumps(doc), TENANT, FILE_ID), VIEWPORTS
        )
        codes = {finding.code for finding in findings}
        self.assertTrue({
            "CONTRAST_LOW", "IMAGE_ALT_MISSING", "BUTTON_NAME_MISSING",
            "INPUT_LABEL_MISSING", "HEADING_SEQUENCE", "TARGET_TOO_SMALL",
        }.issubset(codes))


class Stage057StoreTests(unittest.TestCase):
    def test_artifact_writes_are_idempotent_and_conflicts_are_rejected(self):
        store = SqliteOmniUxStore()

        def save(tenant: str, payload: str, source_sha: str = "b" * 64) -> str:
            artifact_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            return store.save_artifact(tenant, FILE_ID, 1, "react", artifact_sha, source_sha, payload)

        self.assertEqual(save(TENANT, "{}"), "CREATED")
        self.assertEqual(save(TENANT, "{}"), "REPLAY")
        self.assertEqual(save(TENANT, '{"review":true}'), "CREATED")
        with self.assertRaises(OmniUxError):
            save(TENANT, '{"review":"changed source"}', "f" * 64)
        self.assertEqual(save("tenant_beta", "{}"), "CREATED")
        with self.assertRaises(OmniUxError):
            store.save_artifact(TENANT, FILE_ID, 1, "react", "a" * 64, "b" * 64, "tampered payload")
        store.close()

    def test_parallel_duplicate_artifact_submission_is_exactly_once(self):
        store = SqliteOmniUxStore()
        results: list[str] = []
        errors: list[Exception] = []
        def writer() -> None:
            try:
                payload = "{}"
                results.append(store.save_artifact(
                    TENANT, FILE_ID, 1, "react", hashlib.sha256(payload.encode()).hexdigest(), "b" * 64, payload
                ))
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)
        workers = [threading.Thread(target=writer) for _ in range(12)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertFalse(errors)
        self.assertEqual(results.count("CREATED"), 1)
        self.assertEqual(results.count("REPLAY"), 11)
        store.close()

    def test_visual_baselines_reject_incomplete_byte_arrays(self):
        store = SqliteOmniUxStore()
        viewport = Viewport(320, 640)
        rgb = b"\x00\x00\x00"
        snapshot = PixelSnapshot(viewport, rgb, hashlib.sha256(rgb).hexdigest())
        with self.assertRaises(OmniUxError):
            store.save_baseline(TENANT, FILE_ID, snapshot)
        store.close()

    def test_visual_baselines_are_tenant_scoped_immutable_and_hash_checked(self):
        store = SqliteOmniUxStore()
        viewport = Viewport(320, 640)
        rgb = b"\x00\x00\x00" * (viewport.width * viewport.height)
        snapshot = PixelSnapshot(viewport, rgb, hashlib.sha256(rgb).hexdigest())
        self.assertEqual(store.save_baseline(TENANT, FILE_ID, snapshot), "CREATED")
        self.assertEqual(store.save_baseline(TENANT, FILE_ID, snapshot), "REPLAY")
        self.assertIsNone(store.load_baseline("tenant_beta", FILE_ID, viewport))
        self.assertEqual(store.load_baseline(TENANT, FILE_ID, viewport), snapshot)
        changed = PixelSnapshot(viewport, b"\xff\xff\xff" * (viewport.width * viewport.height), "0" * 64)
        with self.assertRaises(OmniUxError):
            store.save_baseline(TENANT, FILE_ID, changed)
        store.close()

    def test_visual_baseline_compare_and_swap_requires_expected_sha(self):
        store = SqliteOmniUxStore()
        viewport = Viewport(320, 640)
        original_rgb = b"\x00\x00\x00" * (viewport.width * viewport.height)
        next_rgb = b"\x10\x10\x10" * (viewport.width * viewport.height)
        original = PixelSnapshot(viewport, original_rgb, hashlib.sha256(original_rgb).hexdigest())
        next_snapshot = PixelSnapshot(viewport, next_rgb, hashlib.sha256(next_rgb).hexdigest())
        store.save_baseline(TENANT, FILE_ID, original)
        with self.assertRaises(OmniUxError):
            store.replace_baseline(TENANT, FILE_ID, next_snapshot, "0" * 64)
        self.assertEqual(store.replace_baseline(TENANT, FILE_ID, next_snapshot, original.sha256), "REPLACED")
        self.assertEqual(store.load_baseline(TENANT, FILE_ID, viewport), next_snapshot)
        store.close()

    def test_auto_layout_reflows_to_vertical_stack_on_mobile_viewport(self):
        doc = parse_design_document(raw_document(), TENANT, FILE_ID)
        renderer = SoftwarePixelRenderer()
        mobile = renderer.render(doc, Viewport(320, 640))
        desktop = renderer.render(doc, Viewport(1440, 900))
        self.assertNotEqual(mobile.sha256, hashlib.sha256(b"\xff" * len(mobile.rgb)).hexdigest())
        self.assertNotEqual(mobile.sha256, desktop.sha256)

    def test_pixel_diff_counts_changed_pixels_not_changed_channels(self):
        viewport = Viewport(320, 640)
        baseline_rgb = bytearray(b"\x00\x00\x00" * (viewport.width * viewport.height))
        current_rgb = bytearray(baseline_rgb)
        current_rgb[0:3] = b"\xff\xff\xff"
        baseline = PixelSnapshot(viewport, bytes(baseline_rgb), hashlib.sha256(baseline_rgb).hexdigest())
        current = PixelSnapshot(viewport, bytes(current_rgb), hashlib.sha256(current_rgb).hexdigest())
        diff = diff_snapshots(baseline, current)
        self.assertEqual(diff.changed_pixels, 1)
        self.assertEqual(diff.total_pixels, 320 * 640)

    def test_visual_diff_rejects_truncated_pixels_even_when_digest_matches(self):
        viewport = Viewport(320, 640)
        truncated = b"\x00\x00\x00"
        snapshot = PixelSnapshot(viewport, truncated, hashlib.sha256(truncated).hexdigest())
        full = b"\x00\x00\x00" * (viewport.width * viewport.height)
        valid = PixelSnapshot(viewport, full, hashlib.sha256(full).hexdigest())
        with self.assertRaises(OmniUxError):
            diff_snapshots(snapshot, valid)


class Stage057PipelineTests(unittest.TestCase):
    def test_pipeline_runs_fixture_codegen_accessibility_and_three_viewport_visual_baselines(self):
        pipeline, store, connector = pipeline_for(raw_document())
        report = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=VIEWPORTS, accept_baseline=True, max_refine_rounds=1,
        )
        self.assertEqual(report.state, PipelineState.SUCCESS)
        self.assertEqual(report.simulation_status, "PASS")
        self.assertEqual(report.deployment_type, "simulation_only")
        self.assertEqual(report.release_admission, "DENY_EXTERNAL_RELEASE")
        self.assertEqual(report.refinement_rounds, 1)
        self.assertEqual(len(report.snapshots), 3)
        self.assertFalse(any(f.severity == "ERROR" for f in report.findings))
        self.assertEqual(connector.calls, 1)
        repeated = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=VIEWPORTS, accept_baseline=False,
        )
        self.assertEqual(repeated.state, PipelineState.SUCCESS)
        self.assertEqual(repeated.store_result, "REPLAY")
        self.assertEqual([diff.changed_pixels for diff in repeated.diffs], [0, 0, 0])
        store.close()

    def test_safe_refiner_only_changes_failing_target_nodes(self):
        raw = valid_document(button_width=30)
        raw["nodes"][0]["children"][2]["bounds"]["width"] = 50
        document = parse_design_document(json.dumps(raw), TENANT, FILE_ID)
        findings = AccessibilityAuditor().audit(document, (VIEWPORTS[0],))
        refined = SafeTargetRefiner().refine(document, findings)
        self.assertEqual(refined.nodes[0].children[1].bounds.width, 44)
        self.assertEqual(refined.nodes[0].children[1].bounds.height, 44)
        self.assertEqual(refined.nodes[0].children[2].bounds.width, 50)
        self.assertEqual(refined.nodes[0].children[2].bounds.height, 48)
        self.assertEqual(refined.nodes[0].children[0], document.nodes[0].children[0])

    def test_pipeline_blocks_missing_baseline_and_unfixed_accessibility(self):
        small_doc = raw_document(button_width=30)
        pipeline, store, _ = pipeline_for(small_doc)
        report = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="svelte", viewports=(VIEWPORTS[0],), accept_baseline=False, max_refine_rounds=0,
        )
        self.assertEqual(report.state, PipelineState.BLOCKED)
        codes = {finding.code for finding in report.findings}
        self.assertIn("TARGET_TOO_SMALL", codes)
        self.assertIn("VISUAL_BASELINE_MISSING", codes)
        store.close()

    def test_pipeline_refuses_cross_tenant_and_transport_faults(self):
        pipeline, store, _ = pipeline_for(raw_document())
        bad_grant_report = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(tenant="tenant_beta"), now_unix=100,
            target="react", viewports=(VIEWPORTS[0],),
        )
        self.assertEqual(bad_grant_report.state, PipelineState.ERROR)
        self.assertEqual(bad_grant_report.release_admission, "DENY")
        store.close()
        timeout_pipeline, timeout_store, _ = pipeline_for(raw_document(), failure=ConnectorFailure.TIMEOUT)
        timeout_report = timeout_pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(VIEWPORTS[0],),
        )
        self.assertEqual(timeout_report.state, PipelineState.ERROR)
        self.assertEqual(timeout_report.simulation_status, "FAIL")
        timeout_store.close()

    def test_pipeline_baseline_replacement_requires_explicit_cas_approval(self):
        pipeline, store, connector = pipeline_for(raw_document())
        viewport = Viewport(320, 640)
        first = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(viewport,), accept_baseline=True,
        )
        changed = raw_document(revision=2, surface="#eeeeee")
        connector._documents[(TENANT, FILE_ID)] = changed
        blocked = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(viewport,),
        )
        self.assertEqual(blocked.simulation_status, "BLOCKED")
        self.assertIn("VISUAL_REGRESSION", {finding.code for finding in blocked.findings})
        connector._documents[(TENANT, FILE_ID)] = changed
        approved = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(viewport,),
            approve_baseline_replacement=True,
            expected_baseline_hashes={(viewport.width, viewport.height): first.snapshots[0].sha256},
        )
        self.assertEqual(approved.simulation_status, "PASS")
        self.assertEqual(approved.baseline_status, "ACCEPTED")
        self.assertNotIn("VISUAL_REGRESSION", {finding.code for finding in approved.findings})
        self.assertEqual(store.load_baseline(TENANT, FILE_ID, viewport).sha256, approved.snapshots[0].sha256)
        store.close()

    def test_pipeline_rejects_invalid_refinement_budget_and_duplicate_viewports(self):
        pipeline, store, _ = pipeline_for(raw_document())
        with self.assertRaises(OmniUxError):
            pipeline.run(
                trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
                target="react", viewports=(VIEWPORTS[0], VIEWPORTS[0]),
            )
        with self.assertRaises(OmniUxError):
            pipeline.run(
                trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
                target="react", viewports=(VIEWPORTS[0],), max_refine_rounds=99,
            )
        store.close()

    def test_visual_regression_is_blocked_after_design_revision_change(self):
        pipeline, store, connector = pipeline_for(raw_document())
        first = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(Viewport(320, 640),), accept_baseline=True,
        )
        self.assertEqual(first.simulation_status, "PASS")
        changed = raw_document(revision=2, surface="#000000")
        connector._documents[(TENANT, FILE_ID)] = changed
        second = pipeline.run(
            trusted_tenant=TENANT, file_id=FILE_ID, grant=grant(), now_unix=100,
            target="react", viewports=(Viewport(320, 640),), accept_baseline=False,
        )
        self.assertEqual(second.simulation_status, "BLOCKED")
        self.assertIn("VISUAL_REGRESSION", {finding.code for finding in second.findings})
        store.close()


if __name__ == "__main__":
    unittest.main()
