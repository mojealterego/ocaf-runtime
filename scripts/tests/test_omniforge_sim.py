import hashlib
import unittest

from scripts.omniforge_sim import (
    AssetCandidate, Body, OmniForgeError, ShaderRequest,
    compile_shader_simulated, simulate_physics, validate_asset_candidate,
)


class ShaderSimulationTests(unittest.TestCase):
    def setUp(self):
        self.glsl = "#version 450\nlayout(local_size_x = 8) in;\nvoid main() { uint x = 1u; x = x + 1u; }"

    def test_pinned_bevy_glsl_fixture_generates_simulated_ir(self):
        result = compile_shader_simulated(ShaderRequest("bevy", "0.15.0", "glsl", self.glsl, 20, 64))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["artifact_kind"], "SIMULATED_SHADER_IR")
        self.assertFalse(result["gpu_execution_verified"])
        self.assertEqual(result["engine_version"], "0.15.0")

    def test_hlsl_and_glsl_three_dimensional_threadgroup_budgets_are_enforced(self):
        hlsl = "[numthreads(8, 8, 1)] void main() { float x = 1; }"
        result = compile_shader_simulated(ShaderRequest("unreal", "5.4", "hlsl", hlsl, 20, 64))
        self.assertEqual(result["workgroup_invocations"], 64)
        with self.assertRaises(OmniForgeError):
            compile_shader_simulated(ShaderRequest("unreal", "5.4", "hlsl", hlsl, 20, 32))
        glsl = self.glsl.replace(
            "local_size_x = 8", "local_size_x = 8, local_size_y = 4, local_size_z = 2"
        )
        result = compile_shader_simulated(ShaderRequest("bevy", "0.15", "glsl", glsl, 20, 64))
        self.assertEqual(result["workgroup_invocations"], 64)
        with self.assertRaises(OmniForgeError):
            compile_shader_simulated(ShaderRequest("bevy", "0.15", "glsl", glsl, 20, 63))

    def test_rejects_unpinned_engine_or_unknown_language(self):
        for request in (
            ShaderRequest("unity", "latest", "glsl", self.glsl, 20, 64),
            ShaderRequest("bevy", "latest", "glsl", self.glsl, 20, 64),
            ShaderRequest("bevy", "0.15", "spirv", self.glsl, 20, 64),
        ):
            with self.subTest(request=request), self.assertRaises(OmniForgeError):
                compile_shader_simulated(request)

    def test_rejects_include_dynamic_loops_and_incomplete_source(self):
        bad_sources = (
            '#include "danger.glsl" void main() {}',
            "void main() { while (true) {} }",
            "void main() { for (int i = 0; i < 10; i++) {} }",
            "void main() {",
            "void main() { x = 1; } @",
        )
        for source in bad_sources:
            with self.subTest(source=source), self.assertRaises(OmniForgeError):
                compile_shader_simulated(ShaderRequest("bevy", "0.15", "glsl", source, 100, 64))

    def test_rejects_exceeded_operation_limit_and_workgroup(self):
        with self.assertRaises(OmniForgeError):
            compile_shader_simulated(ShaderRequest("bevy", "0.15", "glsl", self.glsl, 1, 64))
        with self.assertRaises(OmniForgeError):
            compile_shader_simulated(ShaderRequest("bevy", "0.15", "glsl",
                self.glsl.replace("local_size_x = 8", "local_size_x = 128"), 20, 64))


class PhysicsSimulationTests(unittest.TestCase):
    def test_fixed_step_simulation_is_deterministic(self):
        bodies = (Body("player", 0, 0, 1000, -500), Body("npc", 100, 100, 0, 0))
        first = simulate_physics(bodies, 120, 60)
        second = simulate_physics(bodies, 120, 60)
        self.assertEqual(first["state_sha256"], second["state_sha256"])
        self.assertEqual(first["ticks"], 120)
        self.assertTrue(first["simulation_only"])
        self.assertFalse(first["gpu_execution_verified"])

    def test_rejects_duplicate_entities_invalid_counts_and_float_values(self):
        with self.assertRaises(OmniForgeError):
            simulate_physics((Body("same", 0, 0, 1, 1), Body("same", 2, 2, 1, 1)), 1)
        with self.assertRaises(OmniForgeError):
            simulate_physics((Body("x", 0, 0, 1, 1),), 0)
        with self.assertRaises(OmniForgeError):
            simulate_physics((Body("x", 0, 0, 1.5, 1),), 1)


class AssetPolicyTests(unittest.TestCase):
    def candidate(self, **changes):
        values = {
            "asset_id": "mesh-001", "source_url": "https://assets.example.org/mesh.glb",
            "license_id": "CC-BY-4.0", "sha256": hashlib.sha256(b"mesh").hexdigest(),
            "price_minor": 2500, "tenant_budget_minor": 5000, "approved_by": "reviewer-1",
        }
        values.update(changes)
        return AssetCandidate(**values)

    def test_allowed_asset_passes_without_settlement(self):
        result = validate_asset_candidate(self.candidate(), ("assets.example.org",))
        self.assertEqual(result["status"], "PASS")
        self.assertFalse(result["settlement_performed"])
        self.assertEqual(result["external_purchase"], "DENY")

    def test_rejects_non_allowlisted_host_and_http(self):
        for candidate in (self.candidate(source_url="https://evil.example/mesh.glb"),
                          self.candidate(source_url="http://assets.example.org/mesh.glb"),
                          self.candidate(source_url="https://assets.example.org:8443/mesh.glb"),
                          self.candidate(source_url="https://user:pass@assets.example.org/mesh.glb")):
            with self.subTest(candidate=candidate), self.assertRaises(OmniForgeError):
                validate_asset_candidate(candidate, ("assets.example.org",))

    def test_rejects_unknown_license_invalid_provenance_budget_and_missing_approval(self):
        cases = (
            self.candidate(license_id="UNKNOWN"),
            self.candidate(sha256="no"),
            self.candidate(price_minor=6000),
            self.candidate(approved_by=None),
        )
        for candidate in cases:
            with self.subTest(candidate=candidate), self.assertRaises(OmniForgeError):
                validate_asset_candidate(candidate, ("assets.example.org",))


if __name__ == "__main__":
    unittest.main()
