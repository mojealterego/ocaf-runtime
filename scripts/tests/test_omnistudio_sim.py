import hashlib
import unittest
from concurrent.futures import ThreadPoolExecutor

from scripts.omnistudio_sim import (
    DeterministicMediaProvider, MediaOrchestrator, MediaTask, RightsGrant,
    StudioError, StudioRoleContract, SyncTrack, validate_graph, validate_sync, validate_studio_role,
)


def task(task_id, media_type, provider, dependencies=(), cost=10, retries=2):
    return MediaTask(task_id, media_type, provider, "v1", hashlib.sha256(task_id.encode()).hexdigest(),
                     dependencies, cost, retries)


def rights(tenant="tenant-a", media_types=("image", "audio", "video"),
           operations=("generate",), expiry=9999999999):
    return RightsGrant(tenant, "rights-owner", "CC-BY-4.0", "consent-001",
                       media_types, operations, expiry, hashlib.sha256(b"licensed-source").hexdigest())


class StudioRoleTests(unittest.TestCase):
    def test_rezyser_wizualny_has_only_declared_capabilities(self):
        valid = StudioRoleContract(
            "Rezyser_Wizualny", ("plan_media_dag", "generate_media", "align_tracks", "enforce_rights")
        )
        validate_studio_role(valid)
        with self.assertRaises(StudioError):
            validate_studio_role(StudioRoleContract("Rezyser_Wizualny", ("execute_shell",)))
        with self.assertRaises(StudioError):
            validate_studio_role(StudioRoleContract("unknown", ()))


class GraphValidationTests(unittest.TestCase):
    def test_orders_graph_deterministically(self):
        ordered = validate_graph((
            task("video", "video", "vid", ("audio",)),
            task("audio", "audio", "aud"),
            task("thumbnail", "image", "img"),
        ))
        self.assertEqual([x.task_id for x in ordered], ["audio", "thumbnail", "video"])

    def test_rejects_cycles_unknown_dependencies_duplicate_and_invalid_budget(self):
        cases = (
            (task("a", "audio", "p", ("b",)), task("b", "video", "p", ("a",))),
            (task("a", "audio", "p", ("missing",)),),
            (task("a", "audio", "p"), task("a", "audio", "p")),
            (task("a", "audio", "p", cost=-1),),
            (task("a", "audio", "p", retries=6),),
        )
        for graph in cases:
            with self.subTest(graph=graph), self.assertRaises(StudioError):
                validate_graph(graph)


class RightsAndOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.runner = MediaOrchestrator()
        self.image = DeterministicMediaProvider("img", "v1")
        self.audio = DeterministicMediaProvider("aud", "v1", transient_failures=1)
        self.video = DeterministicMediaProvider("vid", "v1")
        self.providers = {"image": self.image, "audio": self.audio, "video": self.video}

    def test_multimedia_dag_generates_hashed_receipts_with_retry(self):
        graph = (task("still", "image", "img"),
                 task("voice", "audio", "aud"),
                 task("clip", "video", "vid", ("voice", "still")))
        result = self.runner.run("tenant-a", "graph-01", graph, (rights(),), self.providers, 30, 100)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["task_order"], ["still", "voice", "clip"])
        self.assertEqual(len(result["artifacts"]), 3)
        self.assertTrue(all(len(item["artifact_sha256"]) == 64 for item in result["artifacts"]))
        self.assertEqual(self.audio.calls, 2)
        self.assertFalse(result["production_approved"])
        self.assertEqual(result["provider_execution"], "DETERMINISTIC_FIXTURE")

    def test_replay_is_idempotent_and_conflicting_graph_is_denied(self):
        graph = (task("still", "image", "img"),)
        first = self.runner.run("tenant-a", "same", graph, (rights(),), self.providers, 10, 100)
        second = self.runner.run("tenant-a", "same", graph, (rights(),), self.providers, 10, 100)
        self.assertEqual(first, second)
        with self.assertRaises(StudioError):
            self.runner.run("tenant-a", "same", (task("other", "image", "img"),),
                            (rights(),), self.providers, 10, 100)
        changed_grant = RightsGrant(
            "tenant-a", "rights-owner", "CC-BY-4.0", "consent-002", ("image", "audio", "video"),
            ("generate",), 9999999999, hashlib.sha256(b"different licensed source").hexdigest()
        )
        with self.assertRaises(StudioError):
            self.runner.run("tenant-a", "same", graph, (changed_grant,), self.providers, 10, 100)

    def test_rejects_cross_tenant_expired_unlicensed_and_over_budget_workflows(self):
        graph = (task("voice", "audio", "aud"),)
        for grant, budget in ((rights("tenant-b"), 100),
                              (rights(expiry=100), 100),
                              (rights(media_types=("video",)), 100),
                              (rights(), 9)):
            with self.subTest(grant=grant, budget=budget), self.assertRaises(StudioError):
                self.runner.run("tenant-a", "denied-"+str(budget), graph,
                                (grant,), self.providers, budget, 101)

    def test_provider_version_mismatch_and_retry_exhaustion_are_denied(self):
        graph = (task("voice", "audio", "aud", retries=0),)
        with self.assertRaises(StudioError):
            self.runner.run("tenant-a", "retry-fail", graph, (rights(),),
                            {"audio": self.audio}, 10, 100)
        wrong = DeterministicMediaProvider("aud", "v2")
        with self.assertRaises(StudioError):
            self.runner.run("tenant-a", "wrong-version", graph, (rights(),),
                            {"audio": wrong}, 10, 100)

    def test_concurrent_replay_returns_same_receipt(self):
        graph = (task("still", "image", "img"),)
        def run(_):
            return self.runner.run("tenant-a", "concurrent", graph, (rights(),),
                                   {"image": self.image}, 10, 100)
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(run, range(16)))
        self.assertTrue(all(item == receipts[0] for item in receipts))


class SynchronizationTests(unittest.TestCase):
    def test_audio_video_sync_passes_within_tolerance(self):
        result = validate_sync((SyncTrack("audio", "audio", 5, 10000),
                                SyncTrack("video", "video", 20, 10005)), 40)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["start_drift_ms"], 15)

    def test_sync_rejects_drift_missing_media_duplicate_and_invalid_values(self):
        cases = (
            ((SyncTrack("a", "audio", 0, 1000), SyncTrack("v", "video", 200, 1000)), 40),
            ((SyncTrack("a", "audio", 0, 1000), SyncTrack("b", "audio", 0, 1000)), 40),
            ((SyncTrack("a", "audio", -1, 1000), SyncTrack("v", "video", 0, 1000)), 40),
            ((SyncTrack("a", "audio", 0, 1000), SyncTrack("a", "video", 0, 1000)), 40),
        )
        for tracks, tolerance in cases:
            with self.subTest(tracks=tracks), self.assertRaises(StudioError):
                validate_sync(tracks, tolerance)


if __name__ == "__main__":
    unittest.main()
