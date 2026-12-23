import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, RLock, get_ident
from dataclasses import replace
from pathlib import Path

from scripts.omni_ecosystem_sim import (
    BitemporalGraph, BoundedPlanner, BreakerState, CacheEntry, CircuitBreaker,
    ContractPolicy, ConsolidationScheduler, DeploymentApproval, EqualityProofGraph, EqualityStep,
    ErrorMemory, ErrorMemoryEntry, EvolutionCandidate, EvolutionGate, EphemeralToolSandbox, InferenceHypothesis,
    Invariant, LeaseWorkQueue, LoadShedder, MemoryConsolidator, MemoryLayer, MemoryRecord,
    PlanNode, ProviderOffer, ResourceBudget, SearchHypothesis, SlaRouter,
    StageError, StepOutcome, StructuralModel, TypedEmbedding, WorkLease,
    active_inference, betti_zero, bounded_graph_search, bounded_invariant_check,
    execute_bounded, falsifiable_metric, _finite_number,
)


class NumericValidationTests(unittest.TestCase):
    def test_finite_number_accepts_bounded_integers_and_finite_floats(self):
        for value in (0, 1, -(2**63), 2**63 - 1, 0.0, -1.25, 1e308):
            with self.subTest(value=value):
                self.assertTrue(_finite_number(value))

    def test_finite_number_rejects_nonfinite_values_booleans_and_integer_overflow(self):
        for value in (True, False, float("nan"), float("inf"), float("-inf"),
                      2**63, -(2**63) - 1, "1.0", None):
            with self.subTest(value=value):
                self.assertFalse(_finite_number(value))



class Stage067CogTests(unittest.TestCase):
    def test_tenant_memory_and_graph_edge_capacity_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            memory_graph = BitemporalGraph(str(Path(d) / "memory-cap.sqlite"))
            memory_rows = [
                ("tenant_a", f"m{index}", "semantic", "x", 1, 1, "source",
                 "a" * 64, 50, None, 0)
                for index in range(10_000)
            ]
            memory_graph.db.executemany("""INSERT INTO memories
                (tenant,memory_id,layer,content,valid_from,transaction_time,source,
                 source_digest,trust,valid_to,deleted)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", memory_rows)
            body = "over capacity"
            with self.assertRaises(StageError):
                memory_graph.put(MemoryRecord("tenant_a", "overflow", MemoryLayer.SEMANTIC,
                    body, 1, 1, "source", hashlib.sha256(body.encode()).hexdigest(), 90))
            memory_graph.close()

            edge_graph = BitemporalGraph(str(Path(d) / "edge-cap.sqlite"))
            for memory_id in ("a", "b"):
                body = f"node-{memory_id}"
                edge_graph.put(MemoryRecord("tenant_a", memory_id, MemoryLayer.SEMANTIC,
                    body, 1, 1, "source", hashlib.sha256(body.encode()).hexdigest(), 90))
            edge_rows = [
                ("tenant_a", "a", "b", f"relation_{index}", 2, 0)
                for index in range(50_000)
            ]
            edge_graph.db.executemany("""INSERT INTO memory_edges
                (tenant,source_id,target_id,relation,transaction_time,deleted)
                VALUES(?,?,?,?,?,?)""", edge_rows)
            with self.assertRaises(StageError):
                edge_graph.link("tenant_a", "a", "b", "overflow_relation", 3)
            edge_graph.close()

    def test_merge_proposals_enforce_event_count_budget(self):
        events = ((f"event_{index}", "root", f"{index:064x}") for index in range(100_001))
        with self.assertRaises(StageError):
            BitemporalGraph.merge_proposals(events)

    def test_merge_proposals_normalize_iterator_failures(self):
        class BrokenEvents:
            def __iter__(self):
                raise RuntimeError("untrusted iterator")
        with self.assertRaises(StageError):
            BitemporalGraph.merge_proposals(BrokenEvents())

    def test_merge_proposals_reject_malformed_event_shapes(self):
        for events in (
            None,
            [("event", "parent")],
            [("event", "parent", "a" * 64, "extra")],
            [("event", [], "a" * 64)],
        ):
            with self.subTest(events=events), self.assertRaises(StageError):
                BitemporalGraph.merge_proposals(events)

    def test_identifier_grammar_accepts_underscores_and_utf8_is_strict(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            body = "valid UTF-8 ✓"
            record = MemoryRecord("tenant_a", "memory_01", MemoryLayer.SEMANTIC,
                body, 1, 1, "source_01", hashlib.sha256(body.encode("utf-8")).hexdigest(), 90)
            graph.put(record)
            invalid = replace(record, content="invalid \ud800")
            with self.assertRaises(StageError):
                graph.put(invalid)
            graph.close()
        with self.assertRaises(StageError):
            BitemporalGraph.merge_proposals([("event_1", "root", "not-a-sha256")])

    def test_memory_put_is_idempotent_and_rejects_identity_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            text = "stable fact"
            record = MemoryRecord("tenant_a", "m1", MemoryLayer.SEMANTIC, text, 10, 20,
                                  "source_1", hashlib.sha256(text.encode()).hexdigest(), 90)
            self.assertEqual(graph.put(record), graph.put(record))
            changed = replace(record, content="different fact",
                              source_digest=hashlib.sha256(b"different fact").hexdigest())
            with self.assertRaises(StageError):
                graph.put(changed)
            self.assertEqual(len(graph.as_of("tenant_a", 11, 20)), 1)
            graph.close()

    def test_bitemporal_memory_and_graph_tombstones_survive_sqlite_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            database = str(Path(d) / "persistent-memory.sqlite")
            graph = BitemporalGraph(database)
            for memory_id in ("a", "b"):
                body = f"node-{memory_id}"
                graph.put(MemoryRecord("tenant_a", memory_id, MemoryLayer.SEMANTIC,
                    body, 1, 1, "source",
                    hashlib.sha256(body.encode()).hexdigest(), 90))
            graph.link("tenant_a", "a", "b", "supports", 2)
            graph.close()

            reopened = BitemporalGraph(database)
            self.assertEqual(len(reopened.as_of("tenant_a", 3, 3)), 2)
            self.assertEqual(reopened.neighbors("tenant_a", "a", transaction_at=3),
                             [("b", "supports")])
            reopened.delete("tenant_a", "b", 5)
            reopened.close()

            after_restart = BitemporalGraph(database)
            self.assertEqual(len(after_restart.as_of("tenant_a", 3, 4)), 2)
            self.assertEqual(len(after_restart.as_of("tenant_a", 3, 5)), 1)
            self.assertEqual(after_restart.neighbors("tenant_a", "a", transaction_at=4),
                             [("b", "supports")])
            self.assertEqual(after_restart.neighbors("tenant_a", "a", transaction_at=5), [])
            after_restart.close()

    def test_graph_rejects_future_memory_endpoints_and_deduplicates_views(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            for memory_id in ("a", "b"):
                body = f"node-{memory_id}"
                graph.put(MemoryRecord("tenant_a", memory_id, MemoryLayer.SEMANTIC,
                    body, 1, 10 if memory_id == "b" else 1, "source",
                    hashlib.sha256(body.encode()).hexdigest(), 90))
            with self.assertRaises(StageError):
                graph.link("tenant_a", "a", "b", "supports", 5)
            graph.link("tenant_a", "a", "b", "supports", 11)
            graph.link("tenant_a", "a", "b", "supports", 12)
            self.assertEqual(graph.neighbors("tenant_a", "a", transaction_at=12),
                             [("b", "supports")])
            graph.close()

    def test_graph_cycle_check_ignores_edges_from_future_transactions(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            for memory_id in ("a", "b", "c"):
                body = f"node-{memory_id}"
                graph.put(MemoryRecord("tenant_a", memory_id, MemoryLayer.SEMANTIC,
                    body, 1, 1, "source", hashlib.sha256(body.encode()).hexdigest(), 90))
            graph.link("tenant_a", "b", "a", "supports", 20)
            graph.link("tenant_a", "a", "b", "supports", 10)
            with self.assertRaises(StageError):
                graph.link("tenant_a", "a", "b", "supports", 30)
            graph.close()

    def test_delete_is_idempotent_only_for_same_tombstone_transaction(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            body = "delete-once"
            graph.put(MemoryRecord("tenant_a", "m", MemoryLayer.SEMANTIC,
                body, 1, 1, "source", hashlib.sha256(body.encode()).hexdigest(), 90))
            graph.delete("tenant_a", "m", 5)
            graph.delete("tenant_a", "m", 5)
            with self.assertRaises(StageError):
                graph.delete("tenant_a", "m", 6)
            graph.close()

    def test_bitemporal_delete_preserves_pre_delete_snapshot_and_graph(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            records = []
            for memory_id in ("a", "b"):
                body = f"node-{memory_id}"
                records.append(MemoryRecord("tenant_a", memory_id, MemoryLayer.SEMANTIC,
                    body, 1, 1, "source", hashlib.sha256(body.encode()).hexdigest(), 90))
            graph.put(records[0]); graph.put(records[1])
            graph.link("tenant_a", "a", "b", "supports", 2)
            self.assertEqual(len(graph.as_of("tenant_a", 3, 3)), 2)
            self.assertEqual(graph.neighbors("tenant_a", "a", transaction_at=3), [("b", "supports")])
            graph.delete("tenant_a", "b", 5)
            self.assertEqual(len(graph.as_of("tenant_a", 3, 4)), 2)
            self.assertEqual(len(graph.as_of("tenant_a", 3, 5)), 1)
            self.assertEqual(graph.neighbors("tenant_a", "a", transaction_at=4), [("b", "supports")])
            self.assertEqual(graph.neighbors("tenant_a", "a", transaction_at=5), [])
            self.assertEqual(graph.neighbors("tenant_a", "a"), [])
            replacement = MemoryRecord("tenant_a", "b", MemoryLayer.SEMANTIC,
                "replacement", 6, 6, "source",
                hashlib.sha256(b"replacement").hexdigest(), 90)
            with self.assertRaises(StageError):
                graph.put(replacement)
            graph.delete("tenant_a", "b", 5)
            graph.close()

    def test_memory_rejects_signed_64_bit_timestamp_overflow(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            body = "time boundary"
            digest = hashlib.sha256(body.encode()).hexdigest()
            base = MemoryRecord("tenant_a", "m", MemoryLayer.SEMANTIC, body, 1, 1,
                                "source", digest, 90)
            for record in (replace(base, valid_from=2**63),
                           replace(base, transaction_time=2**63),
                           replace(base, valid_to=2**63)):
                with self.subTest(record=record), self.assertRaises(StageError):
                    graph.put(record)
            for query in ((2**63, 1), (1, 2**63)):
                with self.subTest(query=query), self.assertRaises(StageError):
                    graph.as_of("tenant_a", query[0], query[1])
            graph.close()

    def test_memory_rejects_boolean_and_noninteger_temporal_fields(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            body = "valid"
            digest = hashlib.sha256(body.encode()).hexdigest()
            base = MemoryRecord("tenant_a", "m1", MemoryLayer.SEMANTIC, body, 1, 1,
                                "source", digest, 90)
            for record in (replace(base, valid_from=True),
                           replace(base, transaction_time=True),
                           replace(base, trust=True),
                           replace(base, valid_to=True)):
                with self.subTest(record=record), self.assertRaises(StageError):
                    graph.put(record)
            graph.close()

    def test_bitemporal_tenant_and_layer_queries(self):
        with tempfile.TemporaryDirectory() as d:
            graph=BitemporalGraph(str(Path(d)/"memory.sqlite"))
            content="verified fact"
            graph.put(MemoryRecord("tenant_a","m1",MemoryLayer.SEMANTIC,content,10,20,
                                   "source_1",hashlib.sha256(content.encode()).hexdigest(),90))
            self.assertEqual(len(graph.as_of("tenant_a",11,21)),1)
            self.assertEqual(graph.as_of("tenant_b",11,21),[])
            self.assertEqual(graph.as_of("tenant_a",11,21,MemoryLayer.EPISODIC),[])
            self.assertEqual(graph.as_of("tenant_a",9,21),[])
            with self.assertRaises(StageError): graph.as_of("tenant_a",11,21,"semantic")
            graph.close()

    def test_poisoned_or_tampered_memory_denied(self):
        with tempfile.TemporaryDirectory() as d:
            graph=BitemporalGraph(str(Path(d)/"m.db"))
            with self.assertRaises(StageError):
                graph.put(MemoryRecord("t","m",MemoryLayer.WORKING,"poison",1,1,"s",
                    hashlib.sha256(b"poison").hexdigest(),5))
            with self.assertRaises(StageError):
                graph.put(MemoryRecord("t","m",MemoryLayer.WORKING,"truth",1,1,"s","0"*64,99))
            graph.close()

    def test_delete_and_deterministic_offline_merge(self):
        with tempfile.TemporaryDirectory() as d:
            graph=BitemporalGraph(str(Path(d)/"m.db"))
            text="remember"; graph.put(MemoryRecord("t","m",MemoryLayer.EPISODIC,text,1,1,
                "s",hashlib.sha256(text.encode()).hexdigest(),80))
            graph.delete("t","m",2)
            self.assertEqual(graph.as_of("t",3,3),[])
            events=[("e2","root","b"*64),("e1","root","a"*64)]
            self.assertEqual(graph.merge_proposals(events),graph.merge_proposals(reversed(events)))
            graph.close()

    def test_knowledge_graph_edges_are_tenant_scoped_and_acyclic(self):
        with tempfile.TemporaryDirectory() as d:
            graph=BitemporalGraph(str(Path(d)/"graph.db"))
            for mid in ("a","b","c"):
                value=f"node-{mid}"
                graph.put(MemoryRecord("tenant_a",mid,MemoryLayer.SEMANTIC,value,1,1,
                    "source",hashlib.sha256(value.encode()).hexdigest(),90))
            graph.link("tenant_a","a","b","supports",2)
            graph.link("tenant_a","b","c","supports",3)
            self.assertEqual(graph.neighbors("tenant_a","a"),[("b","supports")])
            self.assertEqual(graph.neighbors("tenant_b","a"),[])
            with self.assertRaises(StageError):
                graph.link("tenant_a","c","a","supports",4)
            graph.delete("tenant_a","b",5)
            self.assertEqual(graph.neighbors("tenant_a","a"),[])
            graph.close()


    def test_sqlite_serializes_idempotent_and_conflicting_writes_across_instances(self):
        with tempfile.TemporaryDirectory() as d:
            database = str(Path(d) / "shared-memory.sqlite")
            graph_a = BitemporalGraph(database)
            graph_b = BitemporalGraph(database)
            content = "same transaction payload"
            record = MemoryRecord(
                "tenant_a", "shared_record", MemoryLayer.SEMANTIC, content, 10, 20,
                "source_1", hashlib.sha256(content.encode()).hexdigest(), 90
            )
            barrier = Barrier(2)

            def write_same(graph):
                barrier.wait(timeout=2)
                return graph.put(record)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(write_same, (graph_a, graph_b)))
            self.assertEqual(results, [record.source_digest, record.source_digest])
            self.assertEqual(len(graph_a.as_of("tenant_a", 11, 20)), 1)

            conflict_a = replace(record, memory_id="conflicted_record", content="candidate A",
                source_digest=hashlib.sha256(b"candidate A").hexdigest())
            conflict_b = replace(record, memory_id="conflicted_record", content="candidate B",
                source_digest=hashlib.sha256(b"candidate B").hexdigest())
            conflict_barrier = Barrier(2)

            def write_conflict(graph, candidate):
                conflict_barrier.wait(timeout=2)
                try:
                    graph.put(candidate)
                    return "ACCEPTED"
                except StageError:
                    return "DENIED"

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(
                    lambda args: write_conflict(*args),
                    ((graph_a, conflict_a), (graph_b, conflict_b))
                ))
            self.assertCountEqual(outcomes, ["ACCEPTED", "DENIED"])
            self.assertEqual(
                len(graph_a.as_of("tenant_a", 11, 20)), 2
            )
            graph_a.close()
            graph_b.close()

    def test_as_of_read_waits_for_shared_sqlite_connection_lock(self):
        class ObservedRLock:
            def __init__(self):
                self._lock = RLock()
                self._owner = None
                self._depth = 0
                self.contended = Event()

            def __enter__(self):
                caller = get_ident()
                if self._owner is not None and self._owner != caller:
                    self.contended.set()
                self._lock.acquire()
                if self._owner == caller:
                    self._depth += 1
                else:
                    self._owner = caller
                    self._depth = 1
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                self._depth -= 1
                if self._depth == 0:
                    self._owner = None
                self._lock.release()
                return False

        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            observed_lock = ObservedRLock()
            graph._lock = observed_lock

            with ThreadPoolExecutor(max_workers=1) as pool:
                with graph._lock:
                    pending = pool.submit(graph.as_of, "tenant_a", 1, 1)
                    self.assertTrue(observed_lock.contended.wait(timeout=2))
                    with self.assertRaises(TimeoutError):
                        pending.result(timeout=0.05)
                self.assertEqual(pending.result(timeout=2), [])
            graph.close()

    def test_neighbor_query_rejects_signed_64_bit_timestamp_overflow(self):
        with tempfile.TemporaryDirectory() as d:
            graph = BitemporalGraph(str(Path(d) / "memory.sqlite"))
            with self.assertRaises(StageError):
                graph.neighbors("tenant_a", "memory_1", transaction_at=2**63)
            graph.close()



class Stage068SleepTests(unittest.TestCase):
    def test_same_consolidation_plan_can_commit_only_once_under_concurrency(self):
        old = CacheEntry("old", "a" * 64, .1, 1, 1, 1)
        fresh = CacheEntry("fresh", "b" * 64, .9, 1, 9, 20)
        store = MemoryConsolidator([old, fresh])
        plan = store.plan(10, .2)
        def commit_once(_):
            try:
                store.commit(plan)
                return True
            except StageError:
                return False
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(commit_once, range(32)))
        self.assertEqual(sum(outcomes), 1)
        store.rollback(plan)
        self.assertEqual(set(store.entries), {"old", "fresh"})

    def test_scheduler_completion_is_idempotent_under_concurrency(self):
        scheduler = ConsolidationScheduler(10, 10)
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(lambda _: scheduler.mark_completed(20), range(32)))
        self.assertEqual(sum(outcomes), 1)
        self.assertEqual(scheduler.last_completed_at, 20)

    def test_scheduler_retains_bounded_history_and_recognizes_old_replays(self):
        scheduler = ConsolidationScheduler(1, 1)
        for scheduled_at in range(2, 302):
            self.assertTrue(scheduler.mark_completed(scheduled_at))
        self.assertLessEqual(len(scheduler.completed_windows), 128)
        self.assertEqual(scheduler.last_completed_at, 301)
        self.assertFalse(scheduler.mark_completed(2))
        with self.assertRaises(StageError):
            scheduler.mark_completed(2_000)

    def test_scheduler_rejects_signed_64_bit_timestamp_overflow(self):
        with self.assertRaises(StageError):
            ConsolidationScheduler(10, 2**63)
        scheduler = ConsolidationScheduler(10, 10)
        with self.assertRaises(StageError):
            scheduler.due_windows(2**63)
        with self.assertRaises(StageError):
            scheduler.mark_completed(2**63)

    def test_scheduler_revalidates_mutable_state(self):
        scheduler = ConsolidationScheduler(10, 10)
        scheduler.interval_seconds = True
        with self.assertRaises(StageError):
            scheduler.due_windows(20)
        with self.assertRaises(StageError):
            scheduler.mark_completed(20)
        with self.assertRaises(StageError):
            ConsolidationScheduler(10, 10, completed_windows=[20])

    def test_rollback_and_finalize_require_the_active_plan_object(self):
        entry = CacheEntry("x", "a" * 64, .1, 1, 1, 1)
        store = MemoryConsolidator([entry])
        plan = store.plan(10)
        store.commit(plan)
        forged = replace(plan)
        with self.assertRaises(StageError):
            store.rollback(forged)
        with self.assertRaises(StageError):
            store.finalize(forged)
        store.rollback(plan)
        replay = store.plan(10)
        store.commit(replay)
        store.finalize(replay)
        with self.assertRaises(StageError):
            store.rollback(replay)

    def test_commit_rejects_stale_cache_snapshot_and_modified_plan(self):
        original = CacheEntry("x", "a" * 64, .8, 1, 1, 100)
        store = MemoryConsolidator([original])
        stale_plan = store.plan(2)
        store.entries["x"] = replace(original, quality=.1)
        with self.assertRaises(StageError):
            store.commit(stale_plan)
        store.entries["x"] = original
        tampered_plan = store.plan(2)
        tampered_plan = replace(tampered_plan, keep=(), prune=("x",))
        with self.assertRaises(StageError):
            store.commit(tampered_plan)

    def test_cache_constructor_rejects_unhashable_keys_as_domain_errors(self):
        invalid = CacheEntry([], "a" * 64, .5, 1, 1, 10)
        with self.assertRaises(StageError):
            MemoryConsolidator([invalid])

    def test_commit_rejects_boolean_plan_counters(self):
        entry = CacheEntry("x", "a" * 64, .9, 1, 1, 10)
        store = MemoryConsolidator([entry])
        plan = store.plan(2)
        with self.assertRaises(StageError):
            store.commit(replace(plan, baseline_hits=True))
        with self.assertRaises(StageError):
            store.commit(replace(plan, projected_hits=True))

    def test_cache_constructor_bounds_infinite_iterables(self):
        def infinite_entries():
            index = 0
            while True:
                yield CacheEntry(f"entry_{index}", "a" * 64, .5, 1, 1, 10)
                index += 1
        with self.assertRaises(StageError):
            MemoryConsolidator(infinite_entries())

    def test_commit_rejects_noniterable_constructor_input(self):
        with self.assertRaises(StageError):
            MemoryConsolidator(None)

    def test_cache_constructor_rejects_duplicate_and_invalid_entries(self):
        duplicate = CacheEntry("same", "a" * 64, .5, 1, 1, 10)
        with self.assertRaises(StageError):
            MemoryConsolidator([duplicate, duplicate])
        with self.assertRaises(StageError):
            MemoryConsolidator([CacheEntry("bad", "z" * 64, .5, 1, 1, 10)])
        with self.assertRaises(StageError):
            MemoryConsolidator([CacheEntry("bad_quality", "a" * 64, float("nan"), 1, 1, 10)])
        with self.assertRaises(StageError):
            MemoryConsolidator([CacheEntry("bad_time", "a" * 64, .5, True, 1, 10)])

    def test_plan_rejects_nonfinite_threshold_and_noninteger_clock(self):
        store = MemoryConsolidator([CacheEntry("x", "a" * 64, .5, 1, 1, 10)])
        with self.assertRaises(StageError):
            store.plan(float("inf"))
        with self.assertRaises(StageError):
            store.plan(True)
        with self.assertRaises(StageError):
            store.plan(2, float("nan"))

    def test_plan_rejects_cache_last_access_from_the_future(self):
        future_entry = CacheEntry("future", "a" * 64, .5, 100, 101, 20)
        store = MemoryConsolidator([future_entry])
        with self.assertRaises(StageError):
            store.plan(100)

    def test_scheduler_rejects_invalid_completion_timestamp(self):
        scheduler = ConsolidationScheduler(10, 10)
        for value in (True, 0, -1, "20", None):
            with self.subTest(value=value), self.assertRaises(StageError):
                scheduler.mark_completed(value)

    def test_decay_prune_and_rollback(self):
        entries=[CacheEntry("fresh","a"*64,.9,1,9,20),CacheEntry("old","b"*64,.8,1,1,2)]
        store=MemoryConsolidator(entries); plan=store.plan(10,.2)
        self.assertIn("fresh",plan.keep); self.assertIn("old",plan.prune)
        store.commit(plan); self.assertEqual(set(store.entries),{"fresh"})
        store.rollback(plan); self.assertEqual(set(store.entries),{"fresh","old"})

    def test_plan_must_cover_exact_snapshot(self):
        store=MemoryConsolidator([CacheEntry("x","c"*64,.5,1,1,5)])
        plan=store.plan(2)
        plan=replace(plan,keep=(),prune=())
        with self.assertRaises(StageError): store.commit(plan)

    def test_scheduler_catch_up_is_bounded_and_idempotent(self):
        from scripts.omni_ecosystem_sim import ConsolidationScheduler
        scheduler=ConsolidationScheduler(interval_seconds=10,last_completed_at=10,max_catch_up=3)
        self.assertEqual(scheduler.due_windows(35),(20,30))
        self.assertTrue(scheduler.mark_completed(20))
        self.assertFalse(scheduler.mark_completed(20))
        self.assertEqual(scheduler.due_windows(35),(30,))
        with self.assertRaises(StageError):
            ConsolidationScheduler(10,10,2).due_windows(50)


class Stage069ArbitrageTests(unittest.TestCase):
    def test_provider_catalog_limit_is_enforced(self):
        offers = [
            ProviderOffer(f"provider_{index}", .5, .1, 10, True, 20)
            for index in range(1001)
        ]
        with self.assertRaises(StageError):
            SlaRouter(offers)

    def test_invalid_provider_contracts_are_rejected_at_admission(self):
        invalid_offers = (
            [ProviderOffer("", .9, .1, 10, True, 20)],
            [ProviderOffer(["unhashable"], .9, .1, 10, True, 20)],
            [ProviderOffer("p", float("nan"), .1, 10, True, 20)],
            [ProviderOffer("p", .9, -.1, 10, True, 20)],
            [ProviderOffer("p", .9, .1, 10, 1, 20)],
            [ProviderOffer("p", .9, .1, 10, True, 0)],
            [ProviderOffer("p", .9, .1, 10, True, 20),
             ProviderOffer("p", .8, .2, 15, True, 30)],
        )
        for offers in invalid_offers:
            with self.subTest(offers=offers), self.assertRaises(StageError):
                SlaRouter(offers)
        with self.assertRaises(StageError):
            SlaRouter([], seed=True)

    def test_invalid_policy_types_fail_closed(self):
        router = SlaRouter([ProviderOffer("p", .9, .1, 10, True, 20)])
        for policy in ((True, .5, 20), (.1, True, 20), (.1, .5, True),
                       (float("nan"), .5, 20)):
            with self.subTest(policy=policy), self.assertRaises(StageError):
                router.choose(epsilon=policy[0], max_cost=policy[1], max_latency_ms=policy[2])

    def test_sla_cost_and_latency_filter_with_batna(self):
        router=SlaRouter([ProviderOffer("a",.9,.2,80,True,100),
                          ProviderOffer("b",.8,.1,50,True,70),
                          ProviderOffer("down",1,.01,1,False,10)])
        decision=router.choose(epsilon=0,max_cost=.5,max_latency_ms=100)
        self.assertEqual(decision.primary,"b"); self.assertEqual(decision.fallback,"a")

    def test_exploration_selects_seeded_alternative_and_is_false_without_one(self):
        offers = [
            ProviderOffer("provider_a", .9, .1, 10, True, 20),
            ProviderOffer("provider_b", .8, .1, 10, True, 20),
            ProviderOffer("provider_c", .7, .1, 10, True, 20),
        ]
        exploratory = SlaRouter(offers, seed=10_001).choose(
            epsilon=1, max_cost=1, max_latency_ms=20
        )
        self.assertTrue(exploratory.exploration)
        self.assertEqual(exploratory.primary, "provider_c")
        self.assertEqual(exploratory.fallback, "provider_a")

        single = SlaRouter([offers[0]], seed=10_001).choose(
            epsilon=1, max_cost=1, max_latency_ms=20
        )
        self.assertFalse(single.exploration)
        self.assertEqual(single.primary, "provider_a")
        self.assertIsNone(single.fallback)

    def test_all_providers_unavailable_fails_closed(self):
        with self.assertRaises(StageError):
            SlaRouter([ProviderOffer("down",.9,.1,10,False,20)]).choose(
                epsilon=0,max_cost=1,max_latency_ms=20)


class Stage070ContractChaosTests(unittest.TestCase):
    def test_breaker_rejects_out_of_range_timestamps(self):
        breaker = CircuitBreaker()
        self.assertFalse(breaker.allow(2**63, "out_of_range"))
        with self.assertRaises(StageError):
            breaker.result(False, 2**63, "out_of_range")

    def test_breaker_rejects_corrupted_public_state_and_invalid_constructor(self):
        with self.assertRaises(StageError):
            CircuitBreaker(failure_threshold=True)
        with self.assertRaises(StageError):
            CircuitBreaker(state="OPEN")
        with self.assertRaises(StageError):
            CircuitBreaker(_in_flight_ids=True)
        breaker = CircuitBreaker()
        breaker.failures = True
        self.assertFalse(breaker.allow(1, "request_1"))
        with self.assertRaises(StageError):
            breaker.result(False, 1, "request_1")

    def test_load_shed_counter_saturates_without_integer_growth(self):
        shedder = LoadShedder(1, 0)
        self.assertEqual(shedder.submit("active_request"), "ADMIT")
        shedder.shed_count = 2**63 - 1
        self.assertEqual(shedder.submit("overflow_request"), "DENY_COUNTER_LIMIT")
        self.assertEqual(shedder.shed_count, 2**63 - 1)

    def test_load_shedder_validates_capacity_and_atomic_state(self):
        for args in ((True, 1), (1, True), (0, 0), (1, -1)):
            with self.subTest(args=args), self.assertRaises(StageError):
                LoadShedder(*args)
        shedder = LoadShedder(1, 0)
        request_ids = [f"request_{index}" for index in range(64)]
        with ThreadPoolExecutor(max_workers=20) as pool:
            outcomes = list(pool.map(shedder.submit, request_ids))
        self.assertEqual(outcomes.count("ADMIT"), 1)
        self.assertEqual(outcomes.count("SHED"), 63)
        self.assertEqual(shedder.in_flight, 1)
        admitted_id = request_ids[outcomes.index("ADMIT")]
        shedder.in_flight = True
        with self.assertRaises(StageError):
            shedder.complete(admitted_id)

    def test_contract_policy_rejects_bool_fields_and_truthy_dependency_results(self):
        for policy in (
            ContractPolicy(True, 1, 10, True),
            ContractPolicy(10, True, 10, True),
            ContractPolicy(10, 1, True, True),
            ContractPolicy(10, 1, 10, 1),
        ):
            with self.subTest(policy=policy):
                self.assertFalse(policy.validate())
        result = execute_bounded(ContractPolicy(10, 1, 10, True), b"x",
                                 lambda _: "yes", now=1)
        self.assertEqual(result, ("INVALID_DEPENDENCY_RESULT", 1))

    def test_dependency_unexpected_exception_fails_closed(self):
        result = execute_bounded(ContractPolicy(10, 2, 10, True), b"x",
            lambda _: (_ for _ in ()).throw(RuntimeError("adapter error")), now=1)
        self.assertEqual(result, ("DEPENDENCY_ERROR", 1))

    def test_half_open_probe_is_single_admission_under_concurrency(self):
        breaker = CircuitBreaker(1, 1)
        self.assertTrue(breaker.allow(1, "initial_request"))
        breaker.result(False, 1, "initial_request")
        request_ids = [f"probe_{index}" for index in range(32)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            admitted = list(pool.map(lambda request_id: breaker.allow(2, request_id), request_ids))
        self.assertEqual(sum(admitted), 1)
        probe_id = request_ids[admitted.index(True)]
        breaker.result(True, 2, probe_id)
        self.assertEqual(breaker.state, BreakerState.CLOSED)

    def test_breaker_rejects_invalid_clock_unadmitted_and_duplicate_results(self):
        breaker = CircuitBreaker(1, 1)
        self.assertFalse(breaker.allow(True, "invalid_clock"))
        with self.assertRaises(StageError):
            breaker.result(1, 1, "missing")
        with self.assertRaises(StageError):
            breaker.result(True, 1, "missing")
        self.assertTrue(breaker.allow(1, "request_1"))
        breaker.result(False, 1, "request_1")
        with self.assertRaises(StageError):
            breaker.result(False, 2, "request_1")

    def test_breaker_exposes_only_immutable_in_flight_snapshot(self):
        breaker = CircuitBreaker()
        self.assertTrue(breaker.allow(1, "active_request"))
        view = breaker.in_flight
        self.assertEqual(view, frozenset({"active_request"}))
        with self.assertRaises(AttributeError):
            view.add("forged_request")
        with self.assertRaises(AttributeError):
            breaker.in_flight = {"forged_request"}
        self.assertEqual(breaker.in_flight, frozenset({"active_request"}))
        breaker.result(True, 1, "active_request")
        self.assertEqual(breaker.in_flight, frozenset())

    def test_breaker_rejects_request_id_replay_after_completed_result(self):
        breaker = CircuitBreaker()
        self.assertTrue(breaker.allow(1, "once_only"))
        breaker.result(True, 1, "once_only")
        self.assertFalse(breaker.allow(2, "once_only"))
        self.assertEqual(breaker.in_flight, set())

    def test_open_breaker_waits_for_late_requests_and_rejects_stale_probe_results(self):
        breaker = CircuitBreaker(failure_threshold=1, reset_after=1)
        self.assertTrue(breaker.allow(10, "request_fail"))
        self.assertTrue(breaker.allow(10, "request_late"))
        breaker.result(False, 10, "request_fail")
        self.assertEqual(breaker.state, BreakerState.OPEN)
        self.assertEqual(breaker.in_flight, {"request_late"})
        self.assertFalse(breaker.allow(11, "too_early"))

        # A pre-open request may finish late, but cannot close the open breaker.
        breaker.result(True, 11, "request_late")
        self.assertEqual(breaker.state, BreakerState.OPEN)
        self.assertEqual(breaker.in_flight, set())
        self.assertTrue(breaker.allow(11, "probe_1"))
        with self.assertRaises(StageError):
            breaker.result(True, 10, "probe_1")
        with self.assertRaises(StageError):
            breaker.result(True, 11, "request_late")
        self.assertTrue(breaker.probe_in_flight)
        breaker.result(True, 11, "probe_1")
        self.assertEqual(breaker.state, BreakerState.CLOSED)

    def test_breaker_requires_unique_bounded_admission_ids(self):
        breaker = CircuitBreaker()
        self.assertTrue(breaker.allow(1, "request_1"))
        self.assertFalse(breaker.allow(1, "request_1"))
        breaker.result(True, 1, "request_1")
        self.assertFalse(breaker.allow(2, "request_1"))
        with self.assertRaises(StageError):
            breaker.result(True, 1, "request_1")
        breaker._in_flight_ids = 1
        self.assertFalse(breaker.allow(2, "request_2"))

    def test_active_request_ledgers_reject_ids_missing_from_seen_history(self):
        breaker = CircuitBreaker()
        breaker._in_flight_ids.add("rogue_breaker_request")
        with self.assertRaises(StageError):
            breaker.result(True, 1, "rogue_breaker_request")

        shedder = LoadShedder(max_in_flight=1, max_queued=0)
        shedder._in_flight_ids.add("rogue_shedder_request")
        shedder.in_flight = 1
        with self.assertRaises(StageError):
            shedder.complete("rogue_shedder_request")

    def test_bounded_retry_and_open_breaker(self):
        calls = []
        result, n = execute_bounded(ContractPolicy(100, 3, 100, True), b"x",
            lambda i: calls.append(i) or i == 3, now=1)
        self.assertEqual((result, n), ("SUCCESS", 3))
        breaker = CircuitBreaker(2, 5)
        for index in range(2):
            request_id = f"failure_{index}"
            self.assertTrue(breaker.allow(1, request_id))
            breaker.result(False, 1, request_id)
        self.assertEqual(breaker.state, BreakerState.OPEN)
        self.assertFalse(breaker.allow(2, "too_soon"))
        self.assertTrue(breaker.allow(6, "half_open_probe"))

    def test_execute_bounded_accepts_success_before_monotonic_deadline(self):
        ticks = iter((10, 10, 20))
        calls = []
        result = execute_bounded(
            ContractPolicy(10, 1, 16, True),
            b"payload",
            lambda attempt: calls.append(attempt) or True,
            now=1,
            clock_ns=lambda: next(ticks),
        )
        self.assertEqual(result, ("SUCCESS", 1))
        self.assertEqual(calls, [1])

    def test_execute_bounded_detects_overrun_after_dependency_returns(self):
        ticks = iter((10, 10, 10_000_010))
        calls = []
        result = execute_bounded(
            ContractPolicy(10, 3, 16, True),
            b"payload",
            lambda attempt: calls.append(attempt) or True,
            now=1,
            clock_ns=lambda: next(ticks),
        )
        self.assertEqual(result, ("DEPENDENCY_TIMEOUT", 1))
        self.assertEqual(calls, [1])

    def test_execute_bounded_rejects_none_result_and_monotonic_clock_regression(self):
        none_ticks = iter((10, 10, 11))
        result = execute_bounded(
            ContractPolicy(10, 1, 16, True),
            b"payload",
            lambda _: None,
            now=1,
            clock_ns=lambda: next(none_ticks),
        )
        self.assertEqual(result, ("INVALID_DEPENDENCY_RESULT", 1))

        regressing_ticks = iter((10, 9))
        result = execute_bounded(
            ContractPolicy(10, 1, 16, True),
            b"payload",
            lambda _: True,
            now=1,
            clock_ns=lambda: next(regressing_ticks),
        )
        self.assertEqual(result, ("DENY_INVALID_CLOCK", 0))

    def test_execute_bounded_retries_connection_error_within_shared_deadline(self):
        ticks = iter((0, 0, 1, 1, 2))
        calls = []

        def dependency(attempt):
            calls.append(attempt)
            if attempt == 1:
                raise ConnectionError("simulated offline")
            return True

        result = execute_bounded(
            ContractPolicy(10, 2, 16, True),
            b"payload",
            dependency,
            now=1,
            failure_budget=1,
            clock_ns=lambda: next(ticks),
        )
        self.assertEqual(result, ("SUCCESS", 2))
        self.assertEqual(calls, [1, 2])

    def test_non_idempotent_retry_and_oversize_denied(self):
        self.assertEqual(execute_bounded(ContractPolicy(10, 2, 1, False), b"x",
            lambda _: True, now=1)[0], "DENY_NON_IDEMPOTENT_RETRY")
        self.assertEqual(execute_bounded(ContractPolicy(10, 1, 1, True), b"xx",
            lambda _: True, now=1)[0], "DENY_INVALID_CONTRACT")

    def test_load_shedding_bounds_inflight_queue_and_duplicate_completion(self):
        shedder = LoadShedder(max_in_flight=1, max_queued=1)
        self.assertEqual(shedder.submit("request_a"), "ADMIT")
        self.assertEqual(shedder.submit("request_b"), "QUEUE")
        self.assertEqual(shedder.submit("request_c"), "SHED")
        promoted = shedder.complete("request_a")
        self.assertEqual(promoted, "request_b")
        self.assertEqual((shedder.in_flight, shedder.queued), (1, 0))
        self.assertIsNone(shedder.complete("request_b"))
        with self.assertRaises(StageError):
            shedder.complete("request_a")
        with self.assertRaises(StageError):
            shedder.complete("request_b")
        self.assertEqual(shedder.shed_count, 1)

    def test_corrupt_queued_identity_denies_completion_without_mutation(self):
        shedder = LoadShedder(max_in_flight=1, max_queued=1)
        self.assertEqual(shedder.submit("active_request"), "ADMIT")
        self.assertEqual(shedder.submit("queued_request"), "QUEUE")
        shedder._queued_ids[0] = "invalid queued identity"
        with self.assertRaises(StageError):
            shedder.complete("active_request")
        self.assertEqual(shedder.in_flight, 1)
        self.assertEqual(shedder.queued, 1)
        self.assertEqual(shedder._in_flight_ids, {"active_request"})

    def test_load_shedder_duplicate_request_does_not_consume_capacity_twice(self):
        shedder = LoadShedder(max_in_flight=1, max_queued=1)
        self.assertEqual(shedder.submit("request_a"), "ADMIT")
        self.assertEqual(shedder.submit("request_a"), "DENY_DUPLICATE")
        self.assertEqual(shedder.in_flight, 1)
        self.assertEqual(shedder.queued, 0)
        shedder.complete("request_a")
        self.assertEqual(shedder.in_flight, 0)


class Stage071StrategyTests(unittest.TestCase):
    def test_error_memory_rejects_out_of_range_retry_clock(self):
        memory = ErrorMemory()
        self.assertFalse(memory.retry_allowed("timeout", 2**63))

    def test_error_memory_rejects_corrupted_entries_and_boolean_budget(self):
        memory = ErrorMemory()
        with self.assertRaises(StageError):
            memory.record_failure("timeout", 10, 2, "a" * 64, max_failures=True)
        memory.entries["timeout"] = ErrorMemoryEntry("other", True, 12, "a" * 64)
        self.assertFalse(memory.retry_allowed("timeout", 20))
        with self.assertRaises(StageError):
            memory.record_failure("timeout", 10, 2, "a" * 64)
        memory.entries = {"bad": object()}
        self.assertFalse(memory.retry_allowed("good", 20))
        with self.assertRaises(StageError):
            memory.record_success("good")

    def test_error_memory_failure_count_is_atomic_under_concurrency(self):
        memory = ErrorMemory()
        with ThreadPoolExecutor(max_workers=16) as pool:
            entries = list(pool.map(
                lambda i: memory.record_failure("timeout", 10, 1, f"{i:064x}", max_failures=100),
                range(32)
            ))
        self.assertEqual(memory.entries["timeout"].failures, 32)
        self.assertEqual(max(entry.failures for entry in entries), 32)

    def test_planner_handles_deep_dag_without_python_recursion(self):
        count = 1500
        nodes = [PlanNode(f"n{i:04d}", () if i == 0 else (f"n{i-1:04d}",),
                          "noop", 1.0, 0.0) for i in range(count)]
        order = BoundedPlanner().plan(nodes, max_nodes=count, max_cost=0)
        self.assertEqual(len(order), count)
        self.assertEqual(order[0], "n0000")
        self.assertEqual(order[-1], f"n{count-1:04d}")

    def test_planner_rejects_cost_aggregation_overflow(self):
        nodes = [
            PlanNode("a", (), "noop", 0.0, 1e308),
            PlanNode("b", (), "noop", 0.0, 1e308),
        ]
        with self.assertRaises(StageError):
            BoundedPlanner().plan(nodes, max_nodes=2, max_cost=1e308)

    def test_planner_rejects_single_node_with_excessive_dependencies(self):
        dependencies = tuple(f"dependency_{index}" for index in range(100_001))
        node = PlanNode("node", dependencies, "noop", 1.0, 0.0)
        with self.assertRaises(StageError):
            BoundedPlanner().plan([node], max_nodes=1, max_cost=0)

    def test_planner_rejects_unbounded_node_budget(self):
        with self.assertRaises(StageError):
            BoundedPlanner().plan([], max_nodes=10_001, max_cost=0)

    def test_planner_rejects_boolean_budgets_and_duplicate_dependencies(self):
        planner = BoundedPlanner()
        nodes = [PlanNode("a", (), "noop", 1, 1)]
        with self.assertRaises(StageError):
            planner.plan(nodes, max_nodes=True, max_cost=1)
        with self.assertRaises(StageError):
            planner.plan(nodes, max_nodes=1, max_cost=True)
        with self.assertRaises(StageError):
            planner.plan([PlanNode("a", ("b", "b"), "noop", 1, 1),
                          PlanNode("b", (), "noop", 1, 1)], max_nodes=2, max_cost=3)

    def test_verifier_exceptions_fail_closed(self):
        outcome = StepOutcome("node", True, 1.0, "a" * 64)
        self.assertFalse(BoundedPlanner.verify_outcome(
            "node", outcome, lambda _: (_ for _ in ()).throw(RuntimeError("untrusted verifier"))))
        failed = StepOutcome("node", False, 1.0, "a" * 64)
        self.assertFalse(BoundedPlanner.verify_outcome("node", failed, lambda _: True))

    def test_dag_order_and_independent_verification(self):
        planner=BoundedPlanner()
        nodes=[PlanNode("b",("a",),"act_b",1,1),PlanNode("a",(),"act_a",1,1)]
        self.assertEqual(planner.plan(nodes,max_nodes=3,max_cost=3),("a","b"))
        outcome=StepOutcome("b",True,1,"d"*64)
        self.assertTrue(planner.verify_outcome("b",outcome,lambda _:True))
        self.assertFalse(planner.verify_outcome("b",outcome,lambda _:False))

    def test_cycle_and_budget_rejected(self):
        with self.assertRaises(StageError):
            BoundedPlanner().plan([PlanNode("a",("b",),"x",1,1),
                                   PlanNode("b",("a",),"x",1,1)],max_nodes=3,max_cost=5)

    def test_error_memory_backoff_and_counterfactual_gate(self):
        from scripts.omni_ecosystem_sim import ErrorMemory, counterfactual_check
        memory=ErrorMemory()
        entry=memory.record_failure("timeout",10,2,"a"*64)
        self.assertEqual(entry.next_retry_at,12)
        self.assertFalse(memory.retry_allowed("timeout",11))
        self.assertTrue(memory.retry_allowed("timeout",12))
        self.assertTrue(counterfactual_check(10,12,minimum_improvement=1,verified=True))
        self.assertFalse(counterfactual_check(10,12,minimum_improvement=1,verified=False))
        memory.record_success("timeout")
        self.assertTrue(memory.retry_allowed("timeout",13))


class Stage072EvolutionSenseTests(unittest.TestCase):
    def test_evolution_gate_rejects_corrupted_public_registry_state(self):
        gate = EvolutionGate()
        gate.candidates["bad"] = object()
        candidate = EvolutionCandidate("ok", "a" * 64, "b" * 64, "c" * 64, .999, True)
        with self.assertRaises(StageError):
            gate.submit(candidate)
        gate = EvolutionGate()
        gate.promoted = []
        with self.assertRaises(StageError):
            gate.submit(candidate)

    def test_bounded_graph_search_rejects_out_of_range_visit_counter(self):
        with self.assertRaises(StageError):
            bounded_graph_search([SearchHypothesis("h", .5, .2, .1, visits=2**63)],
                                 max_expansions=1, max_cost=1)

    def test_bounded_graph_search_rejects_bool_budgets_and_malformed_visits(self):
        hypotheses = [SearchHypothesis("h", .5, .2, .1, visits=True)]
        with self.assertRaises(StageError):
            bounded_graph_search(hypotheses, max_expansions=1, max_cost=1)
        with self.assertRaises(StageError):
            bounded_graph_search([SearchHypothesis("h", .5, .2, .1)],
                                 max_expansions=True, max_cost=1)
        with self.assertRaises(StageError):
            bounded_graph_search(["not-a-hypothesis"], max_expansions=1, max_cost=1)

    def test_candidate_boolean_fields_must_be_exact_booleans(self):
        gate = EvolutionGate()
        base = EvolutionCandidate("candidate", "a" * 64, "b" * 64, "c" * 64, .995, True)
        with self.assertRaises(StageError):
            gate.submit(replace(base, shadow_only=1))
        with self.assertRaises(StageError):
            gate.submit(replace(base, regression_free=1))
        with self.assertRaises(StageError):
            gate.submit(replace(base, safety_score=True))

    def test_candidate_promotion_rejects_malformed_identifiers_and_approval_digest(self):
        gate = EvolutionGate()
        with self.assertRaises(StageError):
            gate.promote([], human_approved=True, approved_base_digest="a" * 64)
        with self.assertRaises(StageError):
            gate.promote("candidate", human_approved=1, approved_base_digest="a" * 64)
        with self.assertRaises(StageError):
            gate.promote("candidate", human_approved=True, approved_base_digest="not-a-digest")

    def test_candidate_promotion_is_atomic_under_concurrency(self):
        gate = EvolutionGate()
        candidate = EvolutionCandidate("race", "a" * 64, "b" * 64, "c" * 64, .999, True)
        gate.submit(candidate)
        def promote_once(_):
            try:
                gate.promote("race", human_approved=True, approved_base_digest="a" * 64)
                return True
            except StageError:
                return False
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(promote_once, range(32)))
        self.assertEqual(sum(outcomes), 1)

    def test_shadow_only_then_human_approval(self):
        gate=EvolutionGate()
        c=EvolutionCandidate("c1","a"*64,"b"*64,"c"*64,.995,True)
        gate.submit(c)
        with self.assertRaises(StageError): gate.promote("c1",human_approved=False,approved_base_digest="a"*64)
        gate.promote("c1",human_approved=True,approved_base_digest="a"*64)
        self.assertIn("c1",gate.promoted)
        with self.assertRaises(StageError):
            gate.promote("c1",human_approved=True,approved_base_digest="a"*64)

    def test_changed_base_and_weak_candidate_denied(self):
        gate=EvolutionGate(); gate.submit(EvolutionCandidate("c2","a"*64,"b"*64,"c"*64,.9,True))
        with self.assertRaises(StageError): gate.promote("c2",human_approved=True,approved_base_digest="d"*64)
        with self.assertRaises(StageError):
            gate.submit(EvolutionCandidate("bad","a"*64,"b"*64,"c"*64,.99,False))
        with self.assertRaises(StageError):
            gate.submit(EvolutionCandidate("bad_digest","z"*64,"b"*64,"c"*64,.99,True))

    def test_bounded_graph_search_explores_unvisited_candidate(self):
        hypotheses=[
            SearchHypothesis("exploited",.5,.1,.1,visits=100),
            SearchHypothesis("unvisited",.4,0,.1,visits=0),
        ]
        self.assertEqual(bounded_graph_search(hypotheses,max_expansions=4,max_cost=1).hypothesis_id,
                         "unvisited")


class Stage073VerifyHomeostasisTests(unittest.TestCase):
    def test_resource_reservations_are_atomic_under_concurrency(self):
        budget = ResourceBudget(100, 100, 100)
        with ThreadPoolExecutor(max_workers=20) as pool:
            admitted = list(pool.map(
                lambda _: budget.reserve(tokens=20, memory=1, cpu_ms=1), range(40)
            ))
        self.assertEqual(sum(admitted), 5)
        self.assertEqual(budget.tokens, 100)

    def test_invariant_predicates_cannot_mutate_the_shared_state(self):
        def mutate(state):
            state["x"] = not state["x"]
            return True
        with self.assertRaises(StageError):
            bounded_invariant_check([Invariant("mutator", ("x",), mutate)])

    def test_invariant_checker_caps_total_predicate_evaluations(self):
        invariants = [
            Invariant(f"invariant_{index}", tuple(f"v{n}" for n in range(8)), lambda _: True)
            for index in range(4096)
        ]
        with self.assertRaises(StageError):
            bounded_invariant_check(invariants, max_states=256)

    def test_invariant_checker_rejects_excessive_state_and_invariant_budgets(self):
        with self.assertRaises(StageError):
            bounded_invariant_check([], max_states=65_537)
        many = [Invariant(f"i_{i}", (), lambda _: True) for i in range(4097)]
        with self.assertRaises(StageError):
            bounded_invariant_check(many)

    def test_invariant_predicate_requires_boolean_and_valid_schema(self):
        for invalid in (
            Invariant("truthy", ("x",), lambda _: "yes"),
            Invariant("not_callable", ("x",), None),
            Invariant("bad_variable", ("../escape",), lambda _: True),
            Invariant("duplicate_variable", ("x", "x"), lambda _: True),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(StageError):
                bounded_invariant_check([invalid])
        with self.assertRaises(StageError):
            bounded_invariant_check([], max_states=True)

    def test_resource_budget_rejects_bool_and_invalid_initial_counters(self):
        budget = ResourceBudget(10, 10, 10)
        self.assertFalse(budget.reserve(tokens=True, memory=0, cpu_ms=0))
        self.assertFalse(budget.reserve(tokens=1, memory=-1, cpu_ms=0))
        with self.assertRaises(StageError):
            budget.release(tokens=True, memory=0, cpu_ms=0)
        with self.assertRaises(StageError):
            ResourceBudget(10, 10, 10, tokens=11)
        with self.assertRaises(StageError):
            ResourceBudget(10, 10, 10, cpu_ms=True)
        with self.assertRaises(StageError):
            ResourceBudget(2**63, 10, 10)
        budget.tokens = -1
        self.assertFalse(budget.reserve(tokens=1, memory=0, cpu_ms=0))

    def test_finite_invariants_and_budget_release(self):
        checked=bounded_invariant_check([Invariant("mutex",("a","b"),lambda s:not(s["a"] and s["b"]))])
        self.assertEqual(checked,4)
        budget=ResourceBudget(100,100,100)
        self.assertTrue(budget.reserve(tokens=20,memory=30,cpu_ms=40))
        self.assertFalse(budget.reserve(tokens=90,memory=1,cpu_ms=1))
        budget.release(tokens=20,memory=30,cpu_ms=40)
        self.assertEqual(budget.tokens,0)

    def test_invariant_violation_and_state_explosion_rejected(self):
        with self.assertRaises(StageError):
            bounded_invariant_check([Invariant("false",("x",),lambda _:False)])
        with self.assertRaises(StageError):
            bounded_invariant_check([Invariant("many",tuple("abcdefghijklm"),lambda _:True)])


class Stage074CausalTests(unittest.TestCase):
    def test_deployment_approval_rejects_out_of_range_timestamps(self):
        key = b"deployment-approval-test-key-material-32-bytes!"
        with self.assertRaises(StageError):
            DeploymentApproval.issue(key, "a" * 64, "reviewer", 2**63, "nonce_large_expiry")
        approval = DeploymentApproval.issue(key, "b" * 64, "reviewer", 50, "nonce_large_now")
        with self.assertRaises(StageError):
            approval.consume(key, candidate_digest="b" * 64, now=2**63)

    def test_deployment_approval_nonce_survives_clock_rollback(self):
        key = b"deployment-approval-test-key-material-32-bytes!"
        old = DeploymentApproval.issue(key, "a" * 64, "reviewer", 20, "nonce_clock_rollback")
        copied = replace(old)
        old.consume(key, candidate_digest="a" * 64, now=10)
        newer = DeploymentApproval.issue(key, "b" * 64, "reviewer", 100, "nonce_clock_advance")
        newer.consume(key, candidate_digest="b" * 64, now=30)
        with self.assertRaises(StageError):
            copied.consume(key, candidate_digest="a" * 64, now=11)

    def test_deployment_approval_copy_cannot_replay_same_nonce(self):
        key = b"deployment-approval-test-key-material-32-bytes!"
        approval = DeploymentApproval.issue(key, "a" * 64, "reviewer", 50, "copy_nonce")
        copied = replace(approval)
        approval.consume(key, candidate_digest="a" * 64, now=10)
        with self.assertRaises(StageError):
            copied.consume(key, candidate_digest="a" * 64, now=10)

    def test_causal_planner_handles_deep_dag_without_recursion(self):
        count = 1500
        equations = {f"node{i:04d}": (lambda values: 1) for i in range(count)}
        parents = {f"node{i:04d}": (() if i == 0 else (f"node{i-1:04d}",))
                   for i in range(count)}
        order = StructuralModel(equations, parents).validate()
        self.assertEqual(len(order), count)
        self.assertEqual(order[0], "node0000")
        self.assertEqual(order[-1], f"node{count-1:04d}")

    def test_deployment_approval_is_single_use_under_concurrency(self):
        key = b"deployment-approval-test-key-material-32-bytes!"
        approval = DeploymentApproval.issue(key, "a" * 64, "reviewer", 50, "nonce_concurrency")
        def consume_once(_):
            try:
                approval.consume(key, candidate_digest="a" * 64, now=10)
                return True
            except StageError:
                return False
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(consume_once, range(32)))
        self.assertEqual(sum(outcomes), 1)

    def test_causal_model_rejects_undeclared_exogenous_input(self):
        model = StructuralModel({"node": lambda values: values["declared"]},
                                 {"node": ("declared",)})
        with self.assertRaises(StageError):
            model.simulate({"declared": 1, "unexpected": 2})

    def test_causal_equations_receive_read_only_bounded_inputs(self):
        def mutate(values):
            values["external"] = 99
            return 1
        model = StructuralModel({"node": mutate}, {"node": ("external",)})
        with self.assertRaises(StageError):
            model.simulate({"external": 1})
        overflow = StructuralModel({"node": lambda _: 2**80}, {"node": ("external",)})
        with self.assertRaises(StageError):
            overflow.simulate({"external": 1})

    def test_causal_model_rejects_excessive_dependency_edges(self):
        parents = tuple(f"source_{index}" for index in range(100_001))
        model = StructuralModel({"node": lambda _: 1}, {"node": parents})
        with self.assertRaises(StageError):
            model.validate()

    def test_invalid_causal_model_schema_and_equation_exception_fail_closed(self):
        with self.assertRaises(StageError):
            StructuralModel({"../node": lambda _: 1}, {"../node": ()}).validate()
        with self.assertRaises(StageError):
            StructuralModel({"node": lambda _: 1}, {"node": ("bad/parent",)}).validate()
        model = StructuralModel({"node": lambda _: (_ for _ in ()).throw(RuntimeError())},
                                 {"node": ("input",)})
        with self.assertRaises(StageError):
            model.simulate({"input": 1})

    def test_counterfactual_intervention(self):
        model=StructuralModel(
            {"load":lambda v:v["demand"]*2,"cost":lambda v:v["load"]+v["price"]},
            {"load":("demand",),"cost":("load","price")})
        factual=model.simulate({"demand":3,"price":4})
        counter=model.simulate({"demand":3,"price":4},{"demand":1})
        self.assertEqual(factual["cost"],10); self.assertEqual(counter["cost"],6)
        with self.assertRaises(StageError):
            model.simulate({"demand":3,"price":4},{"undeclared_input":1})

    def test_cycle_and_replayed_deployment_approval_denied(self):
        with self.assertRaises(StageError):
            StructuralModel({"a":lambda v:1},{"a":("a",)}).validate()
        key=b"deployment-approval-test-key-material-32-bytes!"
        approval=DeploymentApproval.issue(key,"a"*64,"reviewer",20,"nonce")
        approval.consume(key,candidate_digest="a"*64,now=10)
        with self.assertRaises(StageError): approval.consume(key,candidate_digest="a"*64,now=11)
        forged=DeploymentApproval.issue(key,"a"*64,"reviewer",20,"nonce_2")
        forged.signature="0"*64
        with self.assertRaises(StageError): forged.consume(key,candidate_digest="a"*64,now=10)


class Stage075LatentAdaptiveTests(unittest.TestCase):
    def test_work_queue_capacity_and_corrupted_state_fail_closed(self):
        queue = LeaseWorkQueue(max_tasks=1)
        lease = queue.claim("task_1", "worker_1", 1, 5)
        queue.complete(lease, 2)
        with self.assertRaises(StageError):
            queue.claim("task_2", "worker_2", 3, 5)
        with self.assertRaises(TypeError):
            queue.leases["bad"] = object()
        queue._leases["bad"] = object()
        with self.assertRaises(StageError):
            queue.claim("task_1", "worker_1", 3, 5)
        with self.assertRaises(StageError):
            LeaseWorkQueue(max_tasks=True)

    def test_work_lease_completion_requires_original_token_object(self):
        queue = LeaseWorkQueue()
        lease = queue.claim("task", "worker", 1, 5)
        copied = replace(lease)
        with self.assertRaises(StageError):
            queue.complete(copied, 2)
        queue.complete(lease, 2)
        queue._completed.add(("unknown_task", 1))
        with self.assertRaises(StageError):
            queue.claim("task", "worker", 3, 5)

    def test_lease_rejects_bool_clock_ttl_and_malformed_completion(self):
        queue = LeaseWorkQueue()
        for now, ttl in ((True, 5), (1, True), (1, 0), (0, 5)):
            with self.subTest(now=now, ttl=ttl), self.assertRaises(StageError):
                queue.claim("task", "worker", now, ttl)
        with self.assertRaises(StageError):
            queue.complete(object(), 1)
        lease = queue.claim("task", "worker", 1, 5)
        with self.assertRaises(StageError):
            queue.complete(lease, True)

    def test_same_worker_reclaim_fences_old_epoch(self):
        queue = LeaseWorkQueue()
        old = queue.claim("task", "worker", 1, 10)
        current = queue.claim("task", "worker", 2, 10)
        self.assertGreater(current.epoch, old.epoch)
        with self.assertRaises(StageError):
            queue.complete(old, 3)
        queue.complete(current, 3)
        with self.assertRaises(StageError):
            queue.complete(current, 3)
        with self.assertRaises((AttributeError, TypeError)):
            current.epoch = 999

    def test_sandbox_tool_registry_is_immutable_and_bounded(self):
        sandbox = EphemeralToolSandbox({"safe": lambda value: value})
        with self.assertRaises(TypeError):
            sandbox.tools["unsafe"] = lambda _: "unapproved"
        with self.assertRaises(AttributeError):
            sandbox.tools = {"unsafe": lambda _: "unapproved"}
        with self.assertRaises(StageError):
            EphemeralToolSandbox({f"tool_{i}": (lambda _: None) for i in range(257)})

    def test_sandbox_rejects_invalid_tool_results_and_wraps_exceptions(self):
        invalid = EphemeralToolSandbox({
            "bad_result": lambda _: object(),
            "raise": lambda _: (_ for _ in ()).throw(RuntimeError("private detail")),
            "large": lambda _: "x" * 17000,
        })
        for name in ("bad_result", "raise", "large"):
            with self.subTest(name=name), self.assertRaises(StageError):
                invalid.invoke(name, {}, allowed=frozenset({name}))

    def test_sandbox_rejects_custom_mapping_implementations(self):
        from collections import UserDict
        sandbox = EphemeralToolSandbox({"safe": lambda value: value})
        with self.assertRaises(StageError):
            sandbox.invoke("safe", {"nested": UserDict({"x": 1})},
                           allowed=frozenset({"safe"}))

    def test_sandbox_rejects_non_json_objects_and_oversized_arguments(self):
        sandbox = EphemeralToolSandbox({"safe": lambda value: value})
        with self.assertRaises(StageError):
            sandbox.invoke("safe", {"object": object()}, allowed=frozenset({"safe"}))
        with self.assertRaises(StageError):
            sandbox.invoke("safe", {"payload": "x" * 9000}, allowed=frozenset({"safe"}))
        with self.assertRaises(StageError):
            sandbox.invoke("safe", {}, allowed=frozenset({"safe"}), max_args=True)

    def test_embedding_model_dimension_binding_and_leases(self):
        self.assertTrue(TypedEmbedding("m","v1",2,(.1,.2)).validate())
        self.assertFalse(TypedEmbedding("m","v1",3,(.1,.2)).validate())
        q=LeaseWorkQueue(); lease=q.claim("task","worker_a",1,5)
        with self.assertRaises(StageError): q.claim("task","worker_b",2,5)
        q.complete(lease,3)
        new=q.claim("task","worker_b",4,5)
        self.assertGreater(new.epoch,lease.epoch)

    def test_stale_lease_and_unlisted_tool_denied(self):
        q=LeaseWorkQueue(); lease=q.claim("t","w",1,1)
        with self.assertRaises(StageError): q.complete(lease,2)
        sandbox=EphemeralToolSandbox({"sum":lambda a:a["x"]+a["y"]})
        self.assertEqual(sandbox.invoke("sum",{"x":2,"y":3},allowed=frozenset({"sum"})),5)
        with self.assertRaises(StageError):
            sandbox.invoke("sum",{"x":1},allowed=frozenset())


class Stage076MathTests(unittest.TestCase):
    def test_proof_graph_iterative_root_handles_deep_parent_chain(self):
        graph = EqualityProofGraph(max_nodes=2000, max_steps=2000)
        graph.parent = {f"node_{index}": f"node_{index+1}" for index in range(1500)}
        graph.parent["node_1500"] = "node_1500"
        graph.add(EqualityStep("node_0", "node_0", "reflexivity"))
        self.assertTrue(graph.proves_equal("node_0", "node_1500"))
        self.assertEqual(graph.parent["node_0"], "node_1500")

    def test_proof_graph_rejects_unhashable_rule_values(self):
        graph = EqualityProofGraph()
        with self.assertRaises(StageError):
            graph.add(EqualityStep("a", "a", []))

    def test_proof_graph_enforces_node_step_and_expression_budgets(self):
        graph = EqualityProofGraph(max_nodes=2, max_steps=1)
        graph.add(EqualityStep("a+b", "b+a", "commutativity"))
        with self.assertRaises(StageError):
            graph.add(EqualityStep("x+0", "x", "identity"))
        with self.assertRaises(StageError):
            EqualityProofGraph(max_nodes=True)
        self.assertFalse(graph.proves_equal("x" * 257, "x" * 257))
        self.assertFalse(graph.verify_receipt(theorem="t", source_digest="a" * 64,
            proof_digest="b" * 64, kernel="lean4", kernel_verified=1))

    def test_selected_equality_proof_graph(self):
        graph=EqualityProofGraph()
        graph.add(EqualityStep("a+b","b+a","commutativity"))
        self.assertTrue(graph.proves_equal("a+b","b+a"))
        self.assertFalse(graph.proves_equal("a+b","c"))
        self.assertTrue(graph.verify_receipt(theorem="comm",source_digest="a"*64,
            proof_digest="b"*64,kernel="lean4",kernel_verified=True))

    def test_unsupported_rule_and_unverified_kernel_denied(self):
        graph=EqualityProofGraph()
        with self.assertRaises(StageError): graph.add(EqualityStep("x","y","llm_says_so"))
        with self.assertRaises(StageError): graph.add(EqualityStep("x","y","commutativity"))
        self.assertFalse(graph.verify_receipt(theorem="t",source_digest="a"*64,
            proof_digest="b"*64,kernel="lean4",kernel_verified=False))


class Stage077InferenceTdaTests(unittest.TestCase):
    def test_inference_and_topology_reject_boolean_and_unbounded_inputs(self):
        with self.assertRaises(StageError):
            active_inference([InferenceHypothesis("h", True, .5, 0.0)])
        with self.assertRaises(StageError):
            active_inference([InferenceHypothesis("h", .5, True, 0.0)])
        with self.assertRaises(StageError):
            betti_zero([(0.0, 0.0)], True)
        with self.assertRaises(StageError):
            betti_zero([(0.0, 0.0)] * 1025, 1.0)
        self.assertFalse(falsifiable_metric(True, 0.0, 0.0))

    def test_posterior_normalizes_and_topology_is_repeatable(self):
        selected,posterior=active_inference([
            InferenceHypothesis("h1",.6,.8,.2),InferenceHypothesis("h2",.4,.5,.8)])
        self.assertEqual(selected,"h1")
        self.assertAlmostEqual(sum(p for _,p in posterior),1.0)
        points=[(0.,0.),(.1,0.),(5.,5.)]
        self.assertEqual(betti_zero(points,.2),2)
        self.assertEqual(betti_zero(points,.2),2)

    def test_invalid_hypotheses_and_falsifiable_metric(self):
        with self.assertRaises(StageError):
            active_inference([InferenceHypothesis("h",0,1,0)])
        with self.assertRaises(StageError):
            EphemeralToolSandbox({"safe":lambda _:None}).invoke("safe",None,allowed=frozenset({"safe"}))
        self.assertTrue(falsifiable_metric(12,10,1))
        self.assertFalse(falsifiable_metric(10.5,10,1))


if __name__ == "__main__":
    unittest.main()
