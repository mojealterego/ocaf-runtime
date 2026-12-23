"""Deterministic, fail-closed engineering models for OCAF stages 0.67–0.77.

These are executable domain models, not production deployments. External
services, hardware, Lean/Z3/cvc5 binaries and model providers are represented
only through explicit interfaces or bounded fixtures. No eval/exec is used.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from collections import deque
from enum import Enum
from hashlib import sha256
import hmac
from itertools import islice, product
import heapq
import json
import math
import sqlite3
import threading
import time
from types import MappingProxyType
from typing import Callable, ClassVar, Iterable, Mapping, Sequence


class StageError(ValueError):
    pass


MAX_MEMORY_RECORDS_PER_TENANT = 10_000
MAX_GRAPH_EDGES_PER_TENANT = 50_000
MAX_MERGE_PROPOSAL_EVENTS = 100_000


def _identifier(value: str, limit: int = 128) -> bool:
    return isinstance(value, str) and value.isascii() and 0 < len(value) <= limit and all(
        ch.isalnum() or ch in "._:-_" for ch in value
    ) and ".." not in value


def _sha256_hex(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        ch in "0123456789abcdef" for ch in value
    )


def _finite_number(value: object) -> bool:
    if type(value) is int:
        return -(2**63) <= value < 2**63
    if type(value) is float:
        return math.isfinite(value)
    return False


# 0.67 — OmniCog + OmniGraph
class MemoryLayer(str, Enum):
    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"


@dataclass(frozen=True)
class MemoryRecord:
    tenant: str
    memory_id: str
    layer: MemoryLayer
    content: str
    valid_from: int
    transaction_time: int
    source: str
    source_digest: str
    trust: int = 50
    valid_to: int | None = None


class BitemporalGraph:
    """SQLite-backed bitemporal memory; merge proposals never grant authority."""

    def __init__(self, path: str):
        if not path or path == ":memory:":
            raise StageError("durable store path required")
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS memories(
            tenant TEXT NOT NULL, memory_id TEXT NOT NULL, layer TEXT NOT NULL,
            content TEXT NOT NULL, valid_from INTEGER NOT NULL,
            transaction_time INTEGER NOT NULL, source TEXT NOT NULL,
            source_digest TEXT NOT NULL, trust INTEGER NOT NULL,
            valid_to INTEGER, deleted INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(tenant,memory_id,transaction_time))""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS memory_asof
            ON memories(tenant,valid_from,transaction_time,valid_to)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS memory_edges(
            tenant TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
            relation TEXT NOT NULL, transaction_time INTEGER NOT NULL,
            deleted INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(tenant,source_id,target_id,relation,transaction_time))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS memory_tombstones(
            tenant TEXT NOT NULL, memory_id TEXT NOT NULL, transaction_time INTEGER NOT NULL,
            PRIMARY KEY(tenant,memory_id,transaction_time))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS edge_tombstones(
            tenant TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
            relation TEXT NOT NULL, transaction_time INTEGER NOT NULL,
            PRIMARY KEY(tenant,source_id,target_id,relation,transaction_time))""")
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def put(self, record: MemoryRecord) -> str:
        if (not isinstance(record, MemoryRecord)
            or not isinstance(record.layer,MemoryLayer)
            or not _identifier(record.tenant) or not _identifier(record.memory_id)
            or not _identifier(record.source)
            or not isinstance(record.content, str) or not 0 < len(record.content) <= 65536
            or type(record.valid_from) is not int or not 0 < record.valid_from < 2**63
            or type(record.transaction_time) is not int or not 0 < record.transaction_time < 2**63
            or type(record.trust) is not int or not 0 <= record.trust <= 100
            or record.valid_to is not None and (
                type(record.valid_to) is not int
                or not record.valid_from < record.valid_to < 2**63
            )):
            raise StageError("invalid memory record")
        try:
            digest = sha256(record.content.encode("utf-8")).hexdigest()
        except UnicodeEncodeError as exc:
            raise StageError("memory content is not valid UTF-8") from exc
        if digest != record.source_digest:
            raise StageError("source digest mismatch")
        if record.trust < 20:
            raise StageError("untrusted or poisoned source")
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                identity = self.db.execute("""SELECT layer,content,valid_from,source,
                    source_digest,trust,valid_to,deleted FROM memories
                    WHERE tenant=? AND memory_id=? AND transaction_time=?""",
                    (record.tenant,record.memory_id,record.transaction_time)).fetchone()
                expected = (record.layer.value,record.content,record.valid_from,record.source,
                            record.source_digest,record.trust,record.valid_to,0)
                if identity is not None:
                    if identity != expected:
                        raise StageError("conflicting memory transaction identity")
                else:
                    tombstone = self.db.execute("""SELECT 1 FROM memory_tombstones
                        WHERE tenant=? AND memory_id=? LIMIT 1""",
                        (record.tenant,record.memory_id)).fetchone()
                    if tombstone is not None:
                        raise StageError("memory ID is permanently tombstoned")
                    tenant_count = self.db.execute(
                        "SELECT COUNT(*) FROM memories WHERE tenant=?",
                        (record.tenant,)
                    ).fetchone()[0]
                    if tenant_count >= MAX_MEMORY_RECORDS_PER_TENANT:
                        raise StageError("tenant memory capacity reached")
                    self.db.execute("""INSERT INTO memories
                        (tenant,memory_id,layer,content,valid_from,transaction_time,
                         source,source_digest,trust,valid_to,deleted)
                        VALUES(?,?,?,?,?,?,?,?,?,?,0)""",
                        (record.tenant,record.memory_id,record.layer.value,record.content,
                         record.valid_from,record.transaction_time,record.source,
                         record.source_digest,record.trust,record.valid_to))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return digest

    def as_of(self, tenant: str, valid_at: int, transaction_at: int,
              layer: MemoryLayer | None = None) -> list[tuple]:
        if (not _identifier(tenant) or type(valid_at) is not int
            or type(transaction_at) is not int
            or not 0 < valid_at < 2**63 or not 0 < transaction_at < 2**63
            or layer is not None and not isinstance(layer,MemoryLayer)):
            raise StageError("invalid as-of query")
        sql = """SELECT m.memory_id,m.layer,m.content,m.valid_from,m.transaction_time,
                        m.source,m.source_digest,m.trust,m.valid_to
                 FROM memories m WHERE m.tenant=? AND m.deleted=0
                   AND m.valid_from<=? AND m.transaction_time<=?
                   AND (m.valid_to IS NULL OR m.valid_to>?)
                   AND NOT EXISTS (
                     SELECT 1 FROM memory_tombstones t
                     WHERE t.tenant=m.tenant AND t.memory_id=m.memory_id
                       AND t.transaction_time<=?
                   )"""
        args: list[object] = [tenant,valid_at,transaction_at,valid_at,transaction_at]
        if layer is not None:
            sql += " AND layer=?"
            args.append(layer.value)
        sql += " ORDER BY memory_id,transaction_time DESC"
        # This connection is shared across threads. Serialize the entire
        # fetch so a writer cannot interleave another transaction on it.
        with self._lock:
            rows = self.db.execute(sql,args).fetchall()
        latest: dict[str,tuple] = {}
        for row in rows:
            latest.setdefault(row[0],row)
        return list(latest.values())

    def link(self, tenant: str, source_id: str, target_id: str,
             relation: str, transaction_time: int) -> None:
        if (not all(_identifier(v) for v in (tenant,source_id,target_id,relation))
            or source_id == target_id or type(transaction_time) is not int
            or not 0 < transaction_time < 2**63):
            raise StageError("invalid graph edge")
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for memory_id in (source_id,target_id):
                    found=self.db.execute("""SELECT 1 FROM memories m
                        WHERE m.tenant=? AND m.memory_id=? AND m.deleted=0
                          AND m.transaction_time<=?
                          AND NOT EXISTS (
                            SELECT 1 FROM memory_tombstones t
                            WHERE t.tenant=m.tenant AND t.memory_id=m.memory_id
                              AND t.transaction_time<=?
                          ) LIMIT 1""",
                        (tenant,memory_id,transaction_time,transaction_time)).fetchone()
                    if found is None: raise StageError("edge endpoint missing or deleted")
                duplicate=self.db.execute("""SELECT 1 FROM memory_edges
                    WHERE tenant=? AND source_id=? AND target_id=? AND relation=?
                      AND transaction_time=? AND deleted=0""",
                    (tenant,source_id,target_id,relation,transaction_time)).fetchone()
                if duplicate is not None:
                    self.db.execute("COMMIT")
                    return
                cycle=self.db.execute("""WITH RECURSIVE reach(node) AS (
                    SELECT e.target_id FROM memory_edges e
                    WHERE e.tenant=? AND e.source_id=? AND e.deleted=0
                      AND e.transaction_time<=?
                      AND NOT EXISTS (
                        SELECT 1 FROM edge_tombstones t
                        WHERE t.tenant=e.tenant AND t.source_id=e.source_id
                          AND t.target_id=e.target_id AND t.relation=e.relation
                          AND t.transaction_time<=?
                      )
                    UNION
                    SELECT e.target_id FROM memory_edges e JOIN reach r
                    ON e.source_id=r.node WHERE e.tenant=? AND e.deleted=0
                      AND e.transaction_time<=?
                      AND NOT EXISTS (
                        SELECT 1 FROM edge_tombstones t
                        WHERE t.tenant=e.tenant AND t.source_id=e.source_id
                          AND t.target_id=e.target_id AND t.relation=e.relation
                          AND t.transaction_time<=?
                      )
                ) SELECT 1 FROM reach WHERE node=? LIMIT 1""",
                    (tenant,target_id,transaction_time,transaction_time,
                     tenant,transaction_time,transaction_time,source_id)).fetchone()
                if cycle is not None: raise StageError("knowledge graph cycle")
                tenant_edges = self.db.execute(
                    "SELECT COUNT(*) FROM memory_edges WHERE tenant=?",
                    (tenant,)
                ).fetchone()[0]
                if tenant_edges >= MAX_GRAPH_EDGES_PER_TENANT:
                    raise StageError("tenant knowledge graph edge capacity reached")
                self.db.execute("""INSERT INTO memory_edges
                    (tenant,source_id,target_id,relation,transaction_time,deleted)
                    VALUES(?,?,?,?,?,0)""",
                    (tenant,source_id,target_id,relation,transaction_time))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def neighbors(self, tenant: str, source_id: str,
                  transaction_at: int | None = None) -> list[tuple[str,str]]:
        if (not _identifier(tenant) or not _identifier(source_id)
            or transaction_at is not None and (
                type(transaction_at) is not int or not 0 < transaction_at < 2**63
            )):
            raise StageError("invalid graph query")
        with self._lock:
            if transaction_at is None:
                rows = self.db.execute("""SELECT DISTINCT e.target_id,e.relation FROM memory_edges e
                    WHERE e.tenant=? AND e.source_id=? AND e.deleted=0
                      AND NOT EXISTS (
                        SELECT 1 FROM edge_tombstones t
                        WHERE t.tenant=e.tenant AND t.source_id=e.source_id
                          AND t.target_id=e.target_id AND t.relation=e.relation
                      )
                    ORDER BY e.target_id,e.relation""",(tenant,source_id)).fetchall()
            else:
                rows = self.db.execute("""SELECT DISTINCT e.target_id,e.relation FROM memory_edges e
                    WHERE e.tenant=? AND e.source_id=? AND e.deleted=0
                      AND e.transaction_time<=?
                      AND NOT EXISTS (
                        SELECT 1 FROM edge_tombstones t
                        WHERE t.tenant=e.tenant AND t.source_id=e.source_id
                          AND t.target_id=e.target_id AND t.relation=e.relation
                          AND t.transaction_time<=?
                      )
                    ORDER BY e.target_id,e.relation""",
                    (tenant,source_id,transaction_at,transaction_at)).fetchall()
            return rows

    def delete(self, tenant: str, memory_id: str, transaction_time: int) -> None:
        if (not _identifier(tenant) or not _identifier(memory_id)
            or type(transaction_time) is not int or not 0 < transaction_time < 2**63):
            raise StageError("invalid deletion")
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                found = self.db.execute("""SELECT 1 FROM memories
                    WHERE tenant=? AND memory_id=? AND transaction_time<=? LIMIT 1""",
                    (tenant,memory_id,transaction_time)).fetchone()
                if found is None:
                    raise StageError("memory not found at deletion transaction")
                prior_tombstone = self.db.execute("""SELECT transaction_time
                    FROM memory_tombstones WHERE tenant=? AND memory_id=?""",
                    (tenant,memory_id)).fetchone()
                if prior_tombstone is not None:
                    if prior_tombstone[0] == transaction_time:
                        self.db.execute("COMMIT")
                        return
                    raise StageError("memory already has a different deletion transaction")
                self.db.execute("""INSERT INTO memory_tombstones
                    (tenant,memory_id,transaction_time) VALUES(?,?,?)""",
                    (tenant,memory_id,transaction_time))
                self.db.execute("""INSERT OR IGNORE INTO edge_tombstones
                    (tenant,source_id,target_id,relation,transaction_time)
                    SELECT tenant,source_id,target_id,relation,?
                    FROM memory_edges WHERE tenant=?
                      AND (source_id=? OR target_id=?) AND deleted=0
                      AND transaction_time<=?""",
                    (transaction_time,tenant,memory_id,memory_id,transaction_time))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    @staticmethod
    def merge_proposals(events: Iterable[tuple[str,str,str]]) -> list[tuple[str,str,str]]:
        """Deterministic CRDT-like proposal merge; output is never authoritative."""
        unique: dict[str,tuple[str,str,str]] = {}
        try:
            iterator = iter(events)
        except Exception as exc:
            raise StageError("merge event iterable required") from exc
        try:
            for index,event in enumerate(iterator, start=1):
                if index>MAX_MERGE_PROPOSAL_EVENTS:
                    raise StageError("merge proposal event budget exceeded")
                if not isinstance(event,(tuple,list)) or len(event)!=3:
                    raise StageError("merge event must contain exactly three fields")
                event_id,parent,digest=event
                if not _identifier(event_id) or not _identifier(parent) or not _sha256_hex(digest):
                    raise StageError("invalid merge event")
                previous = unique.get(event_id)
                candidate = (event_id,parent,digest)
                if previous is not None and previous != candidate:
                    raise StageError("conflicting event identity")
                unique[event_id] = candidate
        except StageError:
            raise
        except Exception as exc:
            raise StageError("merge event source failed during iteration") from exc
        return sorted(unique.values(), key=lambda item:(item[1],item[0],item[2]))


# 0.68 — OmniSleep + OmniPrune
@dataclass(frozen=True)
class CacheEntry:
    key: str
    value_digest: str
    quality: float
    created_at: int
    last_access: int
    ttl: int


@dataclass
class ConsolidationPlan:
    keep: tuple[str,...]
    prune: tuple[str,...]
    baseline_hits: int
    projected_hits: int
    source_digest: str
    planned_at: int
    min_quality: float
    committed: bool = False


class MemoryConsolidator:
    def __init__(self, entries: Iterable[CacheEntry]):
        try:
            supplied = tuple(islice(iter(entries), 100_001))
        except Exception as exc:
            raise StageError("cache entry iterable could not be read") from exc
        if len(supplied)>100_000:
            raise StageError("cache entry capacity reached")
        if any(not isinstance(entry, CacheEntry) for entry in supplied):
            raise StageError("invalid cache entry")
        if any(not self._valid(entry) for entry in supplied):
            raise StageError("invalid cache entry")
        if len({entry.key for entry in supplied}) != len(supplied):
            raise StageError("duplicate cache key")
        self.entries = {entry.key: entry for entry in supplied}
        self._snapshot: dict[str,CacheEntry] | None = None
        self._active_plan: ConsolidationPlan | None = None
        self._lock = threading.RLock()

    @staticmethod
    def _valid(e: CacheEntry) -> bool:
        return (
            isinstance(e, CacheEntry)
            and _identifier(e.key)
            and _sha256_hex(e.value_digest)
            and _finite_number(e.quality)
            and 0 <= e.quality <= 1
            and type(e.created_at) is int and 0 < e.created_at < 2**63
            and type(e.last_access) is int and e.created_at <= e.last_access < 2**63
            and type(e.ttl) is int and 0 < e.ttl < 2**63
        )

    def _snapshot_digest(self) -> str:
        if any(not self._valid(entry) for entry in self.entries.values()):
            raise StageError("cache snapshot contains invalid entry")
        rows = [
            {
                "created_at": entry.created_at,
                "key": entry.key,
                "last_access": entry.last_access,
                "quality": entry.quality,
                "ttl": entry.ttl,
                "value_digest": entry.value_digest,
            }
            for entry in sorted(self.entries.values(), key=lambda item:item.key)
        ]
        payload = json.dumps(rows,sort_keys=True,separators=(",",":"),allow_nan=False)
        return sha256(payload.encode("utf-8")).hexdigest()

    def plan(self, now: int, min_quality: float = .25) -> ConsolidationPlan:
        with self._lock:
            if (type(now) is not int or now <= 0
                or not _finite_number(min_quality) or not 0 <= min_quality <= 1
                or any(not self._valid(e) or e.last_access > now
                       for e in self.entries.values())):
                raise StageError("invalid consolidation input")
            baseline = sum(1 for e in self.entries.values() if now-e.last_access <= e.ttl)
            keep=[]; prune=[]
            for e in self.entries.values():
                age=max(0,now-e.last_access)
                decayed=e.quality * math.exp(-age/max(1,e.ttl))
                (keep if age <= e.ttl and decayed >= min_quality else prune).append(e.key)
            return ConsolidationPlan(
                tuple(sorted(keep)),tuple(sorted(prune)),baseline,len(keep),
                self._snapshot_digest(),now,min_quality
            )

    def commit(self, plan: ConsolidationPlan) -> None:
        with self._lock:
            if (not isinstance(plan,ConsolidationPlan) or type(plan.committed) is not bool
                or plan.committed or self._snapshot is not None or self._active_plan is not None):
                raise StageError("plan already committed or transaction active")
            if (not isinstance(plan.keep,tuple) or not isinstance(plan.prune,tuple)
                or any(not _identifier(key) for key in plan.keep + plan.prune)
                or len(set(plan.keep)) != len(plan.keep)
                or len(set(plan.prune)) != len(plan.prune)
                or set(plan.keep)|set(plan.prune) != set(self.entries)
                or set(plan.keep)&set(plan.prune)):
                raise StageError("plan does not cover current cache")
            if (not _sha256_hex(plan.source_digest)
                or type(plan.baseline_hits) is not int or plan.baseline_hits < 0
                or type(plan.projected_hits) is not int or plan.projected_hits < 0):
                raise StageError("invalid plan digest or counters")
            expected=self.plan(plan.planned_at,plan.min_quality)
            if (plan.source_digest != expected.source_digest
                or plan.keep != expected.keep or plan.prune != expected.prune
                or plan.baseline_hits != expected.baseline_hits
                or plan.projected_hits != expected.projected_hits):
                raise StageError("plan is stale or modified")
            self._snapshot=dict(self.entries)
            self.entries={key:value for key,value in self.entries.items() if key in plan.keep}
            self._active_plan=plan
            plan.committed=True

    def rollback(self, plan: ConsolidationPlan) -> None:
        with self._lock:
            if (not isinstance(plan,ConsolidationPlan) or self._snapshot is None
                or self._active_plan is not plan or plan.committed is not True):
                raise StageError("no matching committed plan to rollback")
            self.entries=self._snapshot
            self._snapshot=None
            self._active_plan=None
            plan.committed=False

    def finalize(self, plan: ConsolidationPlan) -> None:
        with self._lock:
            if (not isinstance(plan,ConsolidationPlan) or self._snapshot is None
                or self._active_plan is not plan or plan.committed is not True):
                raise StageError("no matching committed plan to finalize")
            self._snapshot=None
            self._active_plan=None


@dataclass
class ConsolidationScheduler:
    interval_seconds: int
    last_completed_at: int
    max_catch_up: int = 8
    completed_windows: set[int] = field(default_factory=set)
    schedule_origin: int = field(init=False,default=0)
    _lock: threading.RLock = field(default_factory=threading.RLock,repr=False)

    def __post_init__(self) -> None:
        if type(self.last_completed_at) is int:
            self.schedule_origin=self.last_completed_at
        if not self._valid_state():
            raise StageError("invalid consolidation scheduler state")

    def _valid_state(self) -> bool:
        return (
            type(self.interval_seconds) is int and 1<=self.interval_seconds<=31_536_000
            and type(self.last_completed_at) is int and 0 < self.last_completed_at < 2**63
            and self.last_completed_at+self.interval_seconds < 2**63
            and type(self.schedule_origin) is int
            and 0<self.schedule_origin<=self.last_completed_at
            and type(self.max_catch_up) is int and 1<=self.max_catch_up<=100
            and isinstance(self.completed_windows,set)
            and len(self.completed_windows)<=128
            and all(type(value) is int and self.schedule_origin<value<=self.last_completed_at
                    and (value-self.schedule_origin)%self.interval_seconds==0
                    for value in self.completed_windows)
        )

    def due_windows(self, now: int) -> tuple[int,...]:
        with self._lock:
            if (not self._valid_state() or type(now) is not int
                or not self.last_completed_at<=now<2**63):
                raise StageError("invalid consolidation schedule")
            due=[]
            scheduled=self.last_completed_at+self.interval_seconds
            while scheduled<=now and len(due)<=self.max_catch_up:
                due.append(scheduled)
                scheduled+=self.interval_seconds
            if len(due)>self.max_catch_up:
                raise StageError("consolidation catch-up budget exceeded")
            return tuple(due)

    def mark_completed(self, scheduled_at: int) -> bool:
        with self._lock:
            if not self._valid_state() or type(scheduled_at) is not int or not 0 < scheduled_at < 2**63:
                raise StageError("invalid consolidation completion timestamp or state")
            if scheduled_at<=self.last_completed_at:
                if (scheduled_at>self.schedule_origin
                    and (scheduled_at-self.schedule_origin)%self.interval_seconds==0):
                    return False
                raise StageError("completion timestamp is before the schedule origin")
            expected=self.last_completed_at+self.interval_seconds
            if scheduled_at!=expected:
                raise StageError("out-of-order consolidation completion")
            self.last_completed_at=scheduled_at
            self.completed_windows.add(scheduled_at)
            if len(self.completed_windows)>128:
                self.completed_windows.remove(min(self.completed_windows))
            return True


# 0.69 — OmniArbitrage
@dataclass(frozen=True)
class ProviderOffer:
    provider: str
    quality: float
    cost: float
    latency_ms: float
    healthy: bool
    sla_ms: float


@dataclass(frozen=True)
class RouteDecision:
    primary: str
    fallback: str | None
    exploration: bool
    score: float


class SlaRouter:
    def __init__(self, offers: Sequence[ProviderOffer], seed: int = 1):
        if not isinstance(offers, Sequence) or isinstance(offers, (str, bytes)):
            raise StageError("provider offer sequence required")
        if type(seed) is not int or not 0 <= seed <= 0xFFFFFFFFFFFFFFFF:
            raise StageError("routing seed must be an unsigned 64-bit integer")
        try:
            self.offers=tuple(offers)
        except Exception as exc:
            raise StageError("provider offer source could not be read") from exc
        if len(self.offers)>1000:
            raise StageError("provider offer budget exceeded")
        self.seed=seed
        if any(not isinstance(offer, ProviderOffer) for offer in self.offers):
            raise StageError("invalid provider offer")
        for offer in self.offers:
            numeric=(offer.quality,offer.cost,offer.latency_ms,offer.sla_ms)
            if (not _identifier(offer.provider)
                or type(offer.healthy) is not bool
                or any(not _finite_number(value) for value in numeric)
                or not 0 <= offer.quality <= 1
                or offer.cost < 0 or offer.latency_ms <= 0 or offer.sla_ms <= 0):
                raise StageError("invalid provider offer fields")
        providers=[offer.provider for offer in self.offers]
        if len(set(providers)) != len(providers):
            raise StageError("duplicate provider identity")

    def choose(self, *, epsilon: float, max_cost: float, max_latency_ms: float) -> RouteDecision:
        policy=(epsilon,max_cost,max_latency_ms)
        if (any(not _finite_number(value) for value in policy)
            or not 0 <= epsilon <= 1 or max_cost < 0 or max_latency_ms <= 0):
            raise StageError("invalid routing policy")
        eligible=[o for o in self.offers if o.healthy and o.cost <= max_cost
                  and o.latency_ms <= max_latency_ms and o.latency_ms <= o.sla_ms
                  and 0 <= o.quality <= 1]
        if not eligible:
            raise StageError("no eligible provider; fail closed")
        score=lambda o: o.quality - .25*(o.cost/max(max_cost,1e-9)) - .25*(o.latency_ms/max_latency_ms)
        ranked=sorted(eligible,key=lambda o:(-score(o),o.provider))
        exploration = (
            len(ranked) > 1
            and epsilon > 0
            and self.seed % 10000 < int(epsilon * 10000)
        )
        if exploration:
            alternative_index = 1 + ((self.seed // 10000) % (len(ranked) - 1))
            primary = ranked[alternative_index]
        else:
            primary = ranked[0]
        fallback=next((o.provider for o in ranked if o.provider != primary.provider),None)
        return RouteDecision(primary.provider,fallback,exploration,score(primary))


# 0.70 — OmniContract + OmniChaos
class BreakerState(str,Enum):
    CLOSED="CLOSED"; OPEN="OPEN"; HALF_OPEN="HALF_OPEN"


MAX_BREAKER_IN_FLIGHT = 100_000
MAX_BREAKER_SEEN_REQUESTS = 1_000_000
MAX_LOAD_SHED_SEEN_REQUESTS = 1_000_000


@dataclass
class CircuitBreaker:
    failure_threshold: int = 3
    reset_after: int = 10
    state: BreakerState = BreakerState.CLOSED
    failures: int = 0
    opened_at: int | None = None
    probe_in_flight: bool = False
    _in_flight_ids: set[str] = field(default_factory=set,repr=False)
    probe_request_id: str | None = None
    _seen_request_ids: set[str] = field(default_factory=set,repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock,repr=False)

    @property
    def in_flight(self) -> frozenset[str]:
        """Read-only view of active request IDs."""
        return frozenset(self._in_flight_ids)

    def __post_init__(self) -> None:
        if not self._valid_state():
            raise StageError("invalid circuit breaker initial state")

    def _valid_state(self) -> bool:
        return (
            type(self.failure_threshold) is int and 1<=self.failure_threshold<=100
            and type(self.reset_after) is int and 1<=self.reset_after<=86400
            and isinstance(self.state,BreakerState)
            and type(self.failures) is int and 0<=self.failures<=self.failure_threshold
            and (self.opened_at is None or type(self.opened_at) is int and 0<self.opened_at<2**63)
            and type(self.probe_in_flight) is bool
            and isinstance(self._in_flight_ids,set) and len(self.in_flight)<=MAX_BREAKER_IN_FLIGHT
            and isinstance(self._seen_request_ids,set)
            and len(self._seen_request_ids)<=MAX_BREAKER_SEEN_REQUESTS
            and (self.probe_request_id is None or
                 _identifier(self.probe_request_id) and self.probe_request_id in self._seen_request_ids)
            and self.probe_in_flight == (self.probe_request_id is not None)
            and not (self.state is BreakerState.CLOSED and
                     (self.opened_at is not None or self.probe_in_flight))
            and not (self.state is BreakerState.OPEN and
                     (self.opened_at is None or self.probe_in_flight))
            and not (self.state is BreakerState.HALF_OPEN and
                     (self.opened_at is None or self.in_flight))
        )

    def allow(self, now: int, request_id: str) -> bool:
        if (type(now) is not int or not 0 < now < 2**63
            or not _identifier(request_id)):
            return False
        with self._lock:
            if (not self._valid_state() or request_id in self._seen_request_ids
                or len(self._seen_request_ids)>=MAX_BREAKER_SEEN_REQUESTS):
                return False
            if self.state is BreakerState.OPEN:
                if (self.opened_at is None or now < self.opened_at
                    or now-self.opened_at < self.reset_after or self.in_flight):
                    return False
                self.state=BreakerState.HALF_OPEN
            if self.state is BreakerState.HALF_OPEN:
                if self.probe_in_flight:
                    return False
                self._seen_request_ids.add(request_id)
                self.probe_in_flight=True
                self.probe_request_id=request_id
                return True
            if len(self.in_flight) >= MAX_BREAKER_IN_FLIGHT:
                return False
            self._seen_request_ids.add(request_id)
            self.in_flight.add(request_id)
            return True

    def result(self, success: bool, now: int, request_id: str) -> None:
        if (type(success) is not bool or type(now) is not int or not 0 < now < 2**63
            or not _identifier(request_id)):
            raise StageError("invalid circuit breaker result")
        with self._lock:
            if not self._valid_state():
                raise StageError("circuit breaker state corrupted")
            if self.state is BreakerState.HALF_OPEN:
                if (not self.probe_in_flight or self.probe_request_id != request_id
                    or self.opened_at is None or now < self.opened_at
                    or now-self.opened_at < self.reset_after):
                    raise StageError("half-open result without a matching, mature probe")
                self.probe_in_flight=False
                self.probe_request_id=None
                if success:
                    self.state=BreakerState.CLOSED
                    self.failures=0
                    self.opened_at=None
                else:
                    self.state=BreakerState.OPEN
                    self.opened_at=now
            elif self.state is BreakerState.CLOSED:
                if request_id not in self.in_flight or request_id not in self._seen_request_ids:
                    raise StageError("result without its admitted request")
                self.in_flight.remove(request_id)
                if success:
                    self.failures=0
                else:
                    self.failures+=1
                    if self.failures >= self.failure_threshold:
                        self.state=BreakerState.OPEN
                        self.opened_at=now
            elif self.state is BreakerState.OPEN:
                if (request_id not in self.in_flight or request_id not in self._seen_request_ids
                    or self.opened_at is None or now < self.opened_at):
                    raise StageError("no matching outstanding request for late open-circuit result")
                # A pre-open request may complete late; consume only its own ID.
                # Its result cannot close the breaker or count as a half-open probe.
                self.in_flight.remove(request_id)
            else:
                raise StageError("invalid circuit breaker state")


@dataclass(frozen=True)
class ContractPolicy:
    timeout_ms: int
    max_attempts: int
    max_payload_bytes: int
    idempotent: bool

    def validate(self) -> bool:
        return (
            type(self.timeout_ms) is int and 0 < self.timeout_ms <= 60000
            and type(self.max_attempts) is int and 1 <= self.max_attempts <= 5
            and type(self.max_payload_bytes) is int
            and 1 <= self.max_payload_bytes <= 1_048_576
            and type(self.idempotent) is bool
        )


def execute_bounded(policy: ContractPolicy, payload: bytes,
                    dependency: Callable[[int], bool], *,
                    now: int, failure_budget: int = 2,
                    clock_ns: Callable[[], int] | None = None) -> tuple[str,int]:
    if (not isinstance(policy,ContractPolicy) or not policy.validate()
        or not isinstance(payload,bytes) or len(payload)>policy.max_payload_bytes
        or type(now) is not int or now<=0
        or type(failure_budget) is not int or not 0<=failure_budget<=100
        or not callable(dependency)
        or clock_ns is not None and not callable(clock_ns)):
        return "DENY_INVALID_CONTRACT",0
    if not policy.idempotent and policy.max_attempts>1:
        return "DENY_NON_IDEMPOTENT_RETRY",0

    read_clock = clock_ns if clock_ns is not None else time.monotonic_ns
    try:
        started_ns = read_clock()
    except Exception:
        return "DENY_INVALID_CLOCK",0
    if type(started_ns) is not int or not 0 <= started_ns < 2**63:
        return "DENY_INVALID_CLOCK",0
    deadline_ns = started_ns + policy.timeout_ms * 1_000_000
    if deadline_ns >= 2**63:
        return "DENY_INVALID_CLOCK",0

    attempts=min(policy.max_attempts,failure_budget+1)
    last_clock_ns = started_ns
    for n in range(1,attempts+1):
        try:
            attempt_started_ns = read_clock()
        except Exception:
            return "DENY_INVALID_CLOCK",n-1
        if (type(attempt_started_ns) is not int
            or not last_clock_ns <= attempt_started_ns < 2**63):
            return "DENY_INVALID_CLOCK",n-1
        last_clock_ns = attempt_started_ns
        if attempt_started_ns >= deadline_ns:
            return "DEPENDENCY_TIMEOUT",n-1

        dependency_failed = False
        try:
            succeeded=dependency(n)
        except (TimeoutError,ConnectionError):
            dependency_failed = True
            succeeded = False
        except Exception:
            return "DEPENDENCY_ERROR",n

        try:
            completed_ns = read_clock()
        except Exception:
            return "DENY_INVALID_CLOCK",n
        if (type(completed_ns) is not int
            or not attempt_started_ns <= completed_ns < 2**63):
            return "DENY_INVALID_CLOCK",n
        last_clock_ns = completed_ns
        if completed_ns >= deadline_ns:
            return "DEPENDENCY_TIMEOUT",n

        if dependency_failed:
            continue
        if type(succeeded) is not bool:
            return "INVALID_DEPENDENCY_RESULT",n

        if succeeded:
            return "SUCCESS",n

    return "DEPENDENCY_EXHAUSTED",attempts


@dataclass
class LoadShedder:
    max_in_flight: int
    max_queued: int
    in_flight: int = 0
    queued: int = 0
    shed_count: int = 0
    _in_flight_ids: set[str] = field(default_factory=set,repr=False)
    _queued_ids: deque[str] = field(default_factory=deque,repr=False)
    _seen_request_ids: set[str] = field(default_factory=set,repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock,repr=False)

    def __post_init__(self) -> None:
        if not self._valid_state():
            raise StageError("invalid load shedder configuration")

    def _valid_state(self) -> bool:
        return (
            type(self.max_in_flight) is int and 1<=self.max_in_flight<=100000
            and type(self.max_queued) is int and 0<=self.max_queued<=1000000
            and type(self.in_flight) is int and 0<=self.in_flight<=self.max_in_flight
            and type(self.queued) is int and 0<=self.queued<=self.max_queued
            and type(self.shed_count) is int and 0<=self.shed_count<2**63
            and isinstance(self._in_flight_ids,set)
            and isinstance(self._queued_ids,deque)
            and isinstance(self._seen_request_ids,set)
            and self.in_flight==len(self._in_flight_ids)
            and self.queued==len(self._queued_ids)
            and len(self._in_flight_ids)<=self.max_in_flight
            and len(self._queued_ids)<=self.max_queued
            and len(self._seen_request_ids)<=MAX_LOAD_SHED_SEEN_REQUESTS
        )

    def submit(self, request_id: str) -> str:
        if not _identifier(request_id):
            return "DENY_INVALID_REQUEST"
        with self._lock:
            if not self._valid_state():
                return "DENY_CONFIGURATION"
            if request_id in self._seen_request_ids:
                return "DENY_DUPLICATE"
            if len(self._seen_request_ids)>=MAX_LOAD_SHED_SEEN_REQUESTS:
                return "DENY_REQUEST_LEDGER_CAPACITY"
            self._seen_request_ids.add(request_id)
            if self.in_flight < self.max_in_flight:
                self._in_flight_ids.add(request_id)
                self.in_flight += 1
                return "ADMIT"
            if self.queued < self.max_queued:
                self._queued_ids.append(request_id)
                self.queued += 1
                return "QUEUE"
            if self.shed_count >= 2**63-1:
                return "DENY_COUNTER_LIMIT"
            self.shed_count += 1
            return "SHED"

    def complete(self, request_id: str) -> str | None:
        if not _identifier(request_id):
            raise StageError("invalid load shedder completion ID")
        with self._lock:
            if (not self._valid_state() or request_id not in self._in_flight_ids
                or request_id not in self._seen_request_ids):
                raise StageError("completion does not match an active request")
            candidate: str | None = None
            if self._queued_ids:
                candidate = self._queued_ids[0]
                if (not _identifier(candidate) or candidate not in self._seen_request_ids
                    or candidate in self._in_flight_ids):
                    raise StageError("queued request identity corrupted")
            self._in_flight_ids.remove(request_id)
            self.in_flight -= 1
            promoted: str | None = None
            if candidate is not None:
                promoted = self._queued_ids.popleft()
                self.queued -= 1
                self._in_flight_ids.add(promoted)
                self.in_flight += 1
            return promoted


# 0.71 — OmniStrategy
@dataclass(frozen=True)
class ErrorMemoryEntry:
    signature: str
    failures: int
    next_retry_at: int
    last_failure_digest: str


@dataclass
class ErrorMemory:
    entries: dict[str,ErrorMemoryEntry] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock,repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.entries,dict) or len(self.entries)>10_000:
            raise StageError("invalid error memory store")
        if any(not _identifier(key) or not self._valid_entry(value,key)
               for key,value in self.entries.items()):
            raise StageError("invalid error memory record")

    @staticmethod
    def _valid_entry(entry: object, key: str) -> bool:
        return (
            isinstance(entry,ErrorMemoryEntry)
            and entry.signature==key and _identifier(entry.signature)
            and type(entry.failures) is int and 1<=entry.failures<=100
            and type(entry.next_retry_at) is int
            and 0<entry.next_retry_at<2**63
            and _sha256_hex(entry.last_failure_digest)
        )

    def _valid_state(self) -> bool:
        return (
            isinstance(self.entries,dict) and len(self.entries)<=10_000
            and all(_identifier(key) and self._valid_entry(value,key)
                    for key,value in self.entries.items())
        )

    def record_failure(self, signature: str, now: int, backoff: int,
                       failure_digest: str, max_failures: int = 5) -> ErrorMemoryEntry:
        if (not _identifier(signature) or type(now) is not int or now <= 0
            or type(backoff) is not int or backoff <= 0
            or not _sha256_hex(failure_digest)
            or type(max_failures) is not int or not 1 <= max_failures <= 100
            or now>=2**63 or backoff>=2**63):
            raise StageError("invalid error memory entry")
        with self._lock:
            if not self._valid_state():
                raise StageError("error memory store corrupted")
            previous=self.entries.get(signature)
            if previous is None and len(self.entries)>=10_000:
                raise StageError("error memory capacity reached")
            if previous is not None and not self._valid_entry(previous,signature):
                raise StageError("existing error memory entry corrupted")
            failures=1 if previous is None else previous.failures+1
            if failures>max_failures:
                raise StageError("error retry budget exhausted")
            next_retry=now+backoff*failures
            if next_retry>=2**63:
                raise StageError("error retry deadline overflow")
            entry=ErrorMemoryEntry(signature,failures,next_retry,failure_digest)
            self.entries[signature]=entry
            return entry

    def retry_allowed(self, signature: str, now: int) -> bool:
        if not _identifier(signature) or type(now) is not int or not 0 < now < 2**63:
            return False
        with self._lock:
            if not self._valid_state():
                return False
            entry=self.entries.get(signature)
            if entry is None:
                return True
            return now>=entry.next_retry_at

    def record_success(self, signature: str) -> None:
        if not _identifier(signature):
            raise StageError("invalid error signature")
        with self._lock:
            if not self._valid_state():
                raise StageError("error memory store corrupted")
            self.entries.pop(signature,None)


def counterfactual_check(baseline: float, candidate: float, *,
                         minimum_improvement: float, verified: bool) -> bool:
    values=(baseline,candidate,minimum_improvement)
    if not all(_finite_number(v) for v in values) or minimum_improvement<0:
        raise StageError("invalid counterfactual values")
    return verified is True and candidate>=baseline+minimum_improvement


@dataclass(frozen=True)
class PlanNode:
    node_id: str
    dependencies: tuple[str,...]
    action: str
    expected_gain: float
    cost: float


@dataclass(frozen=True)
class StepOutcome:
    node_id: str
    success: bool
    observed_gain: float
    verifier_digest: str


class BoundedPlanner:
    def plan(self, nodes: Sequence[PlanNode], *, max_nodes: int,
             max_cost: float) -> tuple[str,...]:
        if (not isinstance(nodes, Sequence) or isinstance(nodes, (str, bytes))
            or type(max_nodes) is not int or not 1<=max_nodes<=10_000
            or len(nodes) > max_nodes
            or not _finite_number(max_cost)
            or max_cost < 0):
            raise StageError("planning budget exceeded")
        by_id: dict[str,PlanNode] = {}
        for node in nodes:
            if not isinstance(node, PlanNode):
                raise StageError("invalid plan node type")
            if (not _identifier(node.node_id) or not _identifier(node.action)
                or not isinstance(node.dependencies, tuple) or len(node.dependencies)>100_000
                or any(not _identifier(dep) for dep in node.dependencies)
                or len(set(node.dependencies)) != len(node.dependencies)
                or not _finite_number(node.cost)
                or not _finite_number(node.expected_gain)
                or node.cost < 0):
                raise StageError("invalid plan node")
            if node.node_id in by_id:
                raise StageError("duplicate node")
            by_id[node.node_id] = node
        edge_count = sum(len(node.dependencies) for node in by_id.values())
        if edge_count > 100_000:
            raise StageError("planning dependency edge budget exceeded")
        indegree = {node_id: len(node.dependencies) for node_id,node in by_id.items()}
        dependents: dict[str,list[str]] = {node_id: [] for node_id in by_id}
        for node in by_id.values():
            for dependency in node.dependencies:
                if dependency not in by_id:
                    raise StageError("missing dependency")
                dependents[dependency].append(node.node_id)
        try:
            total_cost = math.fsum(node.cost for node in by_id.values())
        except (OverflowError, ValueError) as exc:
            raise StageError("plan cost aggregation overflow") from exc
        if not math.isfinite(total_cost) or total_cost > max_cost:
            raise StageError("plan cost exceeded")
        ready = [node_id for node_id,degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            node_id = heapq.heappop(ready)
            order.append(node_id)
            for dependent in sorted(dependents[node_id]):
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    heapq.heappush(ready, dependent)
        if len(order) != len(by_id):
            raise StageError("plan cycle")
        return tuple(order)

    @staticmethod
    def verify_outcome(expected_node: str, outcome: StepOutcome,
                       verifier: Callable[[StepOutcome],bool]) -> bool:
        if (not _identifier(expected_node) or not isinstance(outcome, StepOutcome)
            or not callable(verifier) or outcome.node_id != expected_node
            or type(outcome.success) is not bool or not outcome.success
            or type(outcome.observed_gain) not in (int,float)
            or not _finite_number(outcome.observed_gain) or outcome.observed_gain < 0
            or not _sha256_hex(outcome.verifier_digest)):
            return False
        try:
            return verifier(outcome) is True
        except Exception:
            return False


# 0.72 — OmniSense + OmniEvolve
@dataclass(frozen=True)
class EvolutionCandidate:
    candidate_id: str
    base_digest: str
    patch_digest: str
    tests_digest: str
    safety_score: float
    regression_free: bool
    shadow_only: bool = True


@dataclass
class EvolutionGate:
    candidates: dict[str,EvolutionCandidate] = field(default_factory=dict)
    promoted: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock,repr=False,compare=False)

    @staticmethod
    def _valid_candidate(candidate: object, key: str | None = None) -> bool:
        return (
            isinstance(candidate,EvolutionCandidate)
            and _identifier(candidate.candidate_id)
            and (key is None or candidate.candidate_id==key)
            and all(_sha256_hex(value) for value in (
                candidate.base_digest,candidate.patch_digest,candidate.tests_digest
            ))
            and _finite_number(candidate.safety_score)
            and 0<=candidate.safety_score<=1
            and type(candidate.regression_free) is bool
            and candidate.regression_free
            and type(candidate.shadow_only) is bool
            and candidate.shadow_only
        )

    def _valid_state(self) -> bool:
        return (
            isinstance(self.candidates,dict) and len(self.candidates)<=10_000
            and all(self._valid_candidate(candidate,key)
                    for key,candidate in self.candidates.items())
            and isinstance(self.promoted,set)
            and all(_identifier(candidate_id) for candidate_id in self.promoted)
            and self.promoted.issubset(self.candidates)
        )

    def submit(self, candidate: EvolutionCandidate) -> None:
        if not self._valid_candidate(candidate):
            raise StageError("candidate failed shadow gate")
        with self._lock:
            if not self._valid_state():
                raise StageError("evolution registry corrupted")
            if len(self.candidates)>=10_000:
                raise StageError("evolution candidate capacity reached")
            if candidate.candidate_id in self.candidates:
                raise StageError("duplicate candidate")
            self.candidates[candidate.candidate_id]=candidate

    def promote(self, candidate_id: str, *, human_approved: bool,
                approved_base_digest: str) -> None:
        if (not _identifier(candidate_id) or type(human_approved) is not bool
            or not _sha256_hex(approved_base_digest)):
            raise StageError("invalid candidate approval request")
        with self._lock:
            if not self._valid_state():
                raise StageError("evolution registry corrupted")
            candidate=self.candidates.get(candidate_id)
            if candidate is None or human_approved is not True:
                raise StageError("human approval required")
            if candidate.base_digest != approved_base_digest:
                raise StageError("base changed after review")
            if candidate.safety_score < .99 or not candidate.regression_free:
                raise StageError("candidate below release threshold")
            if candidate_id in self.promoted:
                raise StageError("candidate already promoted")
            self.promoted.add(candidate_id)



@dataclass(frozen=True)
class SearchHypothesis:
    hypothesis_id: str
    expected_gain: float
    uncertainty: float
    cost: float
    visits: int = 0


def bounded_graph_search(hypotheses: Sequence[SearchHypothesis], *,
                         max_expansions: int, max_cost: float) -> SearchHypothesis:
    if (not isinstance(hypotheses,Sequence) or isinstance(hypotheses,(str,bytes))
        or type(max_expansions) is not int or not 1<=max_expansions<=10000
        or not hypotheses or len(hypotheses)>max_expansions):
        raise StageError("search expansion budget exhausted")
    if any(not isinstance(h,SearchHypothesis) or not _identifier(h.hypothesis_id)
        or not all(_finite_number(v) for v in (h.expected_gain,h.uncertainty,h.cost))
        or h.cost<0 or not 0<=h.uncertainty<=1
        or type(h.visits) is not int or not 0<=h.visits<2**63 for h in hypotheses):
        raise StageError("invalid hypothesis")
    if not _finite_number(max_cost) or max_cost<0:
        raise StageError("invalid search cost budget")
    eligible=[h for h in hypotheses if h.cost<=max_cost]
    if not eligible: raise StageError("no hypothesis within budget")
    total_visits=sum(h.visits for h in eligible)+1
    exploration=lambda h: math.sqrt(math.log(total_visits+1)/(h.visits+1))
    return max(eligible,key=lambda h:(h.expected_gain-h.uncertainty-h.cost+1.41421356237*exploration(h),h.hypothesis_id))


# 0.73 — OmniVerify + OmniHomeostasis
@dataclass(frozen=True)
class Invariant:
    name: str
    variables: tuple[str,...]
    predicate: Callable[[Mapping[str,bool]],bool]


def bounded_invariant_check(invariants: Sequence[Invariant], *, max_states: int = 4096) -> int:
    if (not isinstance(invariants, Sequence) or isinstance(invariants, (str,bytes))
        or len(invariants)>4096
        or type(max_states) is not int or not 1 <= max_states <= 65_536):
        raise StageError("invalid finite proof budget")
    names: set[str] = set()
    for invariant in invariants:
        if (not isinstance(invariant, Invariant) or not _identifier(invariant.name)
            or not isinstance(invariant.variables, tuple)
            or any(not _identifier(name) for name in invariant.variables)
            or len(set(invariant.variables)) != len(invariant.variables)
            or not callable(invariant.predicate)):
            raise StageError("invalid invariant declaration")
        names.update(invariant.variables)
    states=1<<len(names)
    if states>max_states:
        raise StageError("finite proof state budget exceeded")
    if len(invariants)*states>1_000_000:
        raise StageError("invariant predicate evaluation budget exceeded")
    checked=0
    for bits in product((False,True),repeat=len(names)):
        state=MappingProxyType(dict(zip(sorted(names),bits)))
        for invariant in invariants:
            try:
                result=invariant.predicate(state)
            except Exception as exc:
                raise StageError("invariant evaluation failed") from exc
            if type(result) is not bool:
                raise StageError("invariant predicate must return bool")
            if not result:
                raise StageError(f"invariant violation: {invariant.name}")
        checked+=1
    return checked


@dataclass
class ResourceBudget:
    token_limit: int
    memory_limit: int
    cpu_ms_limit: int
    tokens: int = 0
    memory: int = 0
    cpu_ms: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock,repr=False)

    def __post_init__(self) -> None:
        limits=(self.token_limit,self.memory_limit,self.cpu_ms_limit)
        current=(self.tokens,self.memory,self.cpu_ms)
        if (any(type(value) is not int or not 0 <= value < 2**63 for value in limits)
            or any(type(value) is not int or not 0 <= value < 2**63 for value in current)
            or any(value > limit for value,limit in zip(current,limits))):
            raise StageError("invalid initial resource budget")

    def _valid_state(self) -> bool:
        limits=(self.token_limit,self.memory_limit,self.cpu_ms_limit)
        current=(self.tokens,self.memory,self.cpu_ms)
        return (all(type(value) is int and 0 <= value < 2**63 for value in limits)
                and all(type(value) is int and 0 <= value <= limit and value < 2**63
                        for value,limit in zip(current,limits)))

    def reserve(self, *, tokens: int, memory: int, cpu_ms: int) -> bool:
        requested=(tokens,memory,cpu_ms)
        with self._lock:
            if (not self._valid_state()
                or any(type(value) is not int or value < 0 for value in requested)):
                return False
            if (self.tokens+tokens>self.token_limit or self.memory+memory>self.memory_limit
                or self.cpu_ms+cpu_ms>self.cpu_ms_limit):
                return False
            self.tokens+=tokens
            self.memory+=memory
            self.cpu_ms+=cpu_ms
            return True

    def release(self, *, tokens: int, memory: int, cpu_ms: int) -> None:
        released=(tokens,memory,cpu_ms)
        with self._lock:
            if (not self._valid_state()
                or any(type(value) is not int or value < 0 for value in released)
                or tokens>self.tokens or memory>self.memory or cpu_ms>self.cpu_ms):
                raise StageError("invalid budget release")
            self.tokens-=tokens
            self.memory-=memory
            self.cpu_ms-=cpu_ms


# 0.74 — OmniCausal
@dataclass(frozen=True)
class StructuralModel:
    equations: Mapping[str,Callable[[Mapping[str,int]],int]]
    parents: Mapping[str,tuple[str,...]]

    def validate(self) -> tuple[str,...]:
        if (not isinstance(self.equations, Mapping) or not isinstance(self.parents, Mapping)
            or len(self.equations) > 4096):
            raise StageError("causal mappings or node budget invalid")
        if set(self.equations)!=set(self.parents):
            raise StageError("model nodes mismatch")
        indegree: dict[str,int] = {}
        children: dict[str,list[str]] = {node: [] for node in self.equations}
        edge_count=0
        for node, equation in self.equations.items():
            parent_list=self.parents[node]
            if (not _identifier(node) or not callable(equation)
                or not isinstance(parent_list, tuple) or len(parent_list)>100_000
                or any(not _identifier(parent) for parent in parent_list)
                or len(set(parent_list)) != len(parent_list)):
                raise StageError("invalid causal node declaration")
            edge_count+=len(parent_list)
            if edge_count>100_000:
                raise StageError("causal dependency edge budget exceeded")
            internal=[parent for parent in parent_list if parent in self.equations]
            indegree[node]=len(internal)
            for parent in internal:
                children[parent].append(node)
        ready=[node for node,degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            node=heapq.heappop(ready)
            order.append(node)
            for child in sorted(children[node]):
                indegree[child]-=1
                if indegree[child]==0:
                    heapq.heappush(ready,child)
        if len(order)!=len(self.equations):
            raise StageError("causal cycle")
        return tuple(order)

    def simulate(self, exogenous: Mapping[str,int],
                 interventions: Mapping[str,int] | None = None) -> dict[str,int]:
        order=self.validate()
        if (not isinstance(exogenous, Mapping) or len(exogenous)>100_000
            or interventions is not None and (
                not isinstance(interventions, Mapping) or len(interventions)>4096
            )):
            raise StageError("causal input mappings or budgets invalid")
        interventions={} if interventions is None else interventions
        external_inputs={
            parent for parent_list in self.parents.values()
            for parent in parent_list if parent not in self.equations
        }
        intervention_targets=set(self.equations)|external_inputs
        if (any(not _identifier(k) or k not in external_inputs
                    or type(v) is not int or not -(2**63)<=v<2**63
                for k,v in exogenous.items())
            or any(not _identifier(k) or k not in intervention_targets
                   or type(v) is not int or not -(2**63)<=v<2**63
                   for k,v in interventions.items())):
            raise StageError("invalid exogenous variables or intervention")
        values=dict(exogenous)
        for name,value in interventions.items():
            if name not in self.equations:
                values[name]=value
        for node in order:
            if node in interventions:
                values[node]=interventions[node]
            else:
                if any(parent not in values for parent in self.parents[node]):
                    raise StageError("missing exogenous input")
                try:
                    value=self.equations[node](MappingProxyType(values))
                except Exception as exc:
                    raise StageError("causal equation evaluation failed") from exc
                if type(value) is not int or not -(2**63)<=value<2**63:
                    raise StageError("causal equation returned an invalid integer")
                values[node]=value
        return values

@dataclass
class DeploymentApproval:
    candidate_digest: str
    approver: str
    expires_at: int
    nonce: str
    signature: str
    consumed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock,init=False,repr=False,compare=False)
    _registry_lock: ClassVar[threading.Lock] = threading.Lock()
    _consumed_registry: ClassVar[dict[tuple[str,str],int]] = {}

    @staticmethod
    def _payload(candidate_digest: str, approver: str, expires_at: int, nonce: str) -> bytes:
        return json.dumps({"candidate_digest":candidate_digest,"approver":approver,
            "expires_at":expires_at,"nonce":nonce,"version":1},
            sort_keys=True,separators=(",",":")).encode()

    @classmethod
    def issue(cls, key: bytes, candidate_digest: str, approver: str,
              expires_at: int, nonce: str) -> "DeploymentApproval":
        if (not isinstance(key,bytes) or len(key)<32 or not _sha256_hex(candidate_digest)
            or not _identifier(approver) or not _identifier(nonce)
            or type(expires_at) is not int or not 0 < expires_at < 2**63):
            raise StageError("invalid approval issuance")
        signature=hmac.new(key,cls._payload(candidate_digest,approver,expires_at,nonce),sha256).hexdigest()
        return cls(candidate_digest,approver,expires_at,nonce,signature)

    def consume(self, key: bytes, *, candidate_digest: str, now: int) -> None:
        with self._lock, self._registry_lock:
            if (not isinstance(key,bytes) or len(key)<32 or type(self.consumed) is not bool
                or self.consumed or not _sha256_hex(self.candidate_digest)
                or candidate_digest!=self.candidate_digest
                or not _identifier(self.approver) or not _identifier(self.nonce)
                or type(now) is not int or not 0 < now < 2**63
                or type(self.expires_at) is not int or not 0 < self.expires_at < 2**63
                or now>=self.expires_at or not _sha256_hex(self.signature)):
                raise StageError("invalid or consumed deployment approval")
            expected=hmac.new(key,self._payload(self.candidate_digest,self.approver,
                self.expires_at,self.nonce),sha256).hexdigest()
            if not hmac.compare_digest(expected,self.signature):
                raise StageError("deployment approval signature invalid")
            token_id=(sha256(key).hexdigest(),self.nonce)
            # Retain consumed nonces for the process lifetime: caller-supplied
            # clock rollback must never make a previously used approval reusable.
            if token_id in self._consumed_registry:
                raise StageError("deployment approval nonce already consumed")
            if len(self._consumed_registry)>=100_000:
                raise StageError("deployment approval replay registry capacity reached")
            self._consumed_registry[token_id]=self.expires_at
            self.consumed=True


# 0.75 — OmniLatent + OmniAdaptive
@dataclass(frozen=True)
class TypedEmbedding:
    model_id: str
    model_version: str
    dimension: int
    values: tuple[float,...]

    def validate(self) -> bool:
        return (isinstance(self.values,tuple) and _identifier(self.model_id) and _identifier(self.model_version)
                and type(self.dimension) is int and 1<=self.dimension<=8192 and len(self.values)==self.dimension
                and all(_finite_number(v) for v in self.values))


@dataclass(frozen=True)
class WorkLease:
    task_id: str
    owner: str
    epoch: int
    expires_at: int


class LeaseWorkQueue:
    def __init__(self, max_tasks: int = 10_000):
        if type(max_tasks) is not int or not 1<=max_tasks<=100_000:
            raise StageError("invalid work queue capacity")
        self.max_tasks=max_tasks
        self._leases: dict[str,WorkLease]={}
        self._completed: set[tuple[str,int]]=set()
        self._lock=threading.Lock()

    @property
    def leases(self) -> Mapping[str,WorkLease]:
        return MappingProxyType(self._leases)

    def _valid_state(self) -> bool:
        if (type(self.max_tasks) is not int or not 1<=self.max_tasks<=100_000
            or not isinstance(self._leases,dict) or len(self._leases)>self.max_tasks
            or not isinstance(self._completed,set)
            or len(self._completed)>self.max_tasks):
            return False
        for task_id,lease in self._leases.items():
            if (not _identifier(task_id) or not isinstance(lease,WorkLease)
                or lease.task_id!=task_id or not _identifier(lease.owner)
                or type(lease.epoch) is not int or not 1<=lease.epoch<2**63
                or type(lease.expires_at) is not int or not 0<lease.expires_at<2**63):
                return False
        for item in self._completed:
            if (not isinstance(item,tuple) or len(item)!=2
                or not _identifier(item[0]) or type(item[1]) is not int
                or not 1<=item[1]<2**63):
                return False
            lease=self._leases.get(item[0])
            if lease is None or lease.epoch!=item[1]:
                return False
        return True

    def claim(self, task_id: str, worker: str, now: int, ttl: int) -> WorkLease:
        if (not all(_identifier(x) for x in (task_id,worker))
            or type(now) is not int or now <= 0 or now>=2**63
            or type(ttl) is not int or not 1 <= ttl <= 300
            or now+ttl>=2**63):
            raise StageError("invalid work lease")
        with self._lock:
            if not self._valid_state():
                raise StageError("work queue state corrupted")
            old=self._leases.get(task_id)
            if (old and (task_id,old.epoch) not in self._completed
                and old.expires_at>now and old.owner!=worker):
                raise StageError("lease held by another worker")
            if old is None and len(self._leases)>=self.max_tasks:
                raise StageError("work queue capacity reached")
            if old is not None:
                if old.epoch+1>=2**63:
                    raise StageError("work lease epoch exhausted")
                self._completed.discard((task_id,old.epoch))
            epoch=1 if old is None else old.epoch+1
            lease=WorkLease(task_id,worker,epoch,now+ttl)
            self._leases[task_id]=lease
            return lease

    def complete(self, lease: WorkLease, now: int) -> None:
        if (not isinstance(lease, WorkLease) or not _identifier(lease.task_id)
            or not _identifier(lease.owner) or type(now) is not int or now <= 0
            or not 1<=now<2**63
            or type(lease.epoch) is not int or not 1<=lease.epoch<2**63
            or type(lease.expires_at) is not int or not 0<lease.expires_at<2**63):
            raise StageError("invalid work lease completion")
        with self._lock:
            if not self._valid_state():
                raise StageError("work queue state corrupted")
            current=self._leases.get(lease.task_id)
            key=(lease.task_id,lease.epoch)
            if (current is not lease or current.epoch!=lease.epoch or current.owner!=lease.owner
                or current.expires_at<=now or key in self._completed):
                raise StageError("stale, expired or completed lease")
            self._completed.add(key)



class EphemeralToolSandbox:
    """Allowlisted callable dispatch; never evaluates user-provided code."""
    def __init__(self, tools: Mapping[str,Callable[[Mapping[str,object]],object]]):
        if not isinstance(tools,Mapping) or len(tools)>256:
            raise StageError("invalid or oversized tool registry")
        try:
            entries=tuple(tools.items())
        except Exception as exc:
            raise StageError("tool registry could not be read") from exc
        if any(not _identifier(key) or not callable(tool) for key,tool in entries):
            raise StageError("invalid tool registry")
        object.__setattr__(self,"tools",MappingProxyType(dict(entries)))

    def __setattr__(self, name: str, value: object) -> None:
        if hasattr(self,name):
            raise AttributeError("sandbox registry is immutable")
        object.__setattr__(self,name,value)

    @staticmethod
    def _safe_value(value: object, depth: int = 0) -> bool:
        if depth > 8:
            return False
        if value is None or type(value) is bool:
            return True
        if type(value) is str:
            return len(value) <= 8192
        if type(value) is int:
            return -(2**63) <= value < 2**63
        if type(value) is float:
            return math.isfinite(value)
        if isinstance(value, (list,tuple)):
            return len(value) <= 64 and all(
                EphemeralToolSandbox._safe_value(item,depth+1) for item in value
            )
        if type(value) is dict:
            return (len(value) <= 32
                    and all(type(key) is str and _identifier(key)
                            and EphemeralToolSandbox._safe_value(item,depth+1)
                            for key,item in value.items()))
        return False

    def invoke(self, name: str, args: Mapping[str,object], *,
               allowed: frozenset[str], max_args: int = 32) -> object:
        if (not _identifier(name) or not isinstance(args,dict)
            or type(max_args) is not int or not 0 <= max_args <= 32
            or len(args)>max_args or not isinstance(allowed,frozenset)
            or len(allowed)>256 or any(not _identifier(item) for item in allowed)):
            raise StageError("sandbox capability denied")
        if name not in allowed or name not in self.tools:
            raise StageError("sandbox capability denied")
        if any(not _identifier(k) for k in args) or not all(
            self._safe_value(value) for value in args.values()
        ):
            raise StageError("invalid sandbox arguments")
        try:
            encoded=json.dumps(dict(args),sort_keys=True,separators=(",",":"),
                               ensure_ascii=True,allow_nan=False).encode("utf-8")
        except (TypeError,ValueError,RecursionError) as exc:
            raise StageError("sandbox arguments are not canonical JSON") from exc
        if len(encoded)>16384:
            raise StageError("sandbox argument byte budget exceeded")
        try:
            result = self.tools[name](dict(args))
        except Exception as exc:
            raise StageError("sandbox tool invocation failed") from exc
        if not self._safe_value(result):
            raise StageError("sandbox result type or depth is not permitted")
        try:
            encoded_result=json.dumps(result,sort_keys=True,separators=(",",":"),
                                      ensure_ascii=True,allow_nan=False).encode("utf-8")
        except (TypeError,ValueError,RecursionError) as exc:
            raise StageError("sandbox result is not canonical JSON") from exc
        if len(encoded_result)>16384:
            raise StageError("sandbox result byte budget exceeded")
        return result


# 0.76 — OmniMath
@dataclass(frozen=True)
class EqualityStep:
    left: str
    right: str
    rule: str


class EqualityProofGraph:
    """Small independently checked equality graph; not a Lean/Z3 kernel."""
    ALLOWED_RULES=frozenset({"commutativity","identity","reflexivity"})

    def __init__(self, *, max_nodes: int = 4096, max_steps: int = 8192):
        if (type(max_nodes) is not int or not 1 <= max_nodes <= 65536
            or type(max_steps) is not int or not 1 <= max_steps <= 131072):
            raise StageError("invalid proof graph budget")
        self.max_nodes=max_nodes
        self.max_steps=max_steps
        self.parent: dict[str,str]={}
        self.steps: list[EqualityStep]=[]

    @staticmethod
    def _valid_expression(value: str) -> bool:
        return (isinstance(value,str) and 0 < len(value) <= 256
                and value.isascii() and all(
                    character.isalnum() or character in "_+*/(). -" for character in value
                ) and value.strip() == value)

    def _root(self,x: str) -> str:
        if not self._valid_expression(x):
            raise StageError("invalid proof graph expression")
        if not isinstance(self.parent,dict) or len(self.parent)>self.max_nodes:
            raise StageError("proof graph state corrupted")
        self.parent.setdefault(x,x)
        trail: list[str] = []
        visited: set[str] = set()
        current=x
        while True:
            if current in visited:
                raise StageError("proof graph parent cycle")
            visited.add(current)
            parent=self.parent.get(current)
            if not isinstance(parent,str) or not self._valid_expression(parent):
                raise StageError("proof graph parent reference corrupted")
            if parent==current:
                break
            trail.append(current)
            current=parent
        for item in trail:
            self.parent[item]=current
        return current

    def _existing_root(self, value: str) -> str:
        if not self._valid_expression(value):
            raise StageError("invalid proof graph expression")
        if not isinstance(self.parent,dict) or len(self.parent)>self.max_nodes:
            raise StageError("proof graph state corrupted")
        current=value
        visited: set[str] = set()
        while current in self.parent:
            if current in visited:
                raise StageError("proof graph parent cycle")
            visited.add(current)
            parent=self.parent[current]
            if not isinstance(parent,str) or not self._valid_expression(parent):
                raise StageError("proof graph parent reference corrupted")
            if parent==current:
                return current
            current=parent
        return current

    @classmethod
    def _valid_step(cls, step: EqualityStep) -> bool:
        if (not isinstance(step,EqualityStep)
            or not cls._valid_expression(step.left)
            or not cls._valid_expression(step.right)
            or type(step.rule) is not str or step.rule not in cls.ALLOWED_RULES):
            return False
        if step.rule == "reflexivity":
            return step.left == step.right
        if step.rule == "commutativity":
            parts=step.left.split("+")
            return len(parts)==2 and all(part.strip() for part in parts) and step.right == parts[1] + "+" + parts[0]
        if step.rule == "identity":
            return (step.left.endswith("+0") and bool(step.left[:-2]) and step.right == step.left[:-2]
                    or step.right.endswith("+0") and bool(step.right[:-2]) and step.left == step.right[:-2])
        return False

    def add(self, step: EqualityStep) -> None:
        if not self._valid_step(step):
            raise StageError("untrusted or unsupported proof step")
        new_nodes={step.left,step.right}-self.parent.keys()
        if len(self.steps)>=self.max_steps or len(self.parent)+len(new_nodes)>self.max_nodes:
            raise StageError("proof graph resource budget exceeded")
        a=self._root(step.left); b=self._root(step.right)
        if a!=b: self.parent[max(a,b)]=min(a,b)
        self.steps.append(step)

    def proves_equal(self,left: str,right: str) -> bool:
        if not self._valid_expression(left) or not self._valid_expression(right):
            return False
        return self._existing_root(left)==self._existing_root(right)

    def verify_receipt(self, *, theorem: str, source_digest: str,
                       proof_digest: str, kernel: str, kernel_verified: bool) -> bool:
        return (_identifier(theorem) and _sha256_hex(source_digest) and _sha256_hex(proof_digest)
                and kernel=="lean4" and type(kernel_verified) is bool and kernel_verified is True)


# 0.77 — OmniInference + OmniTDA
@dataclass(frozen=True)
class InferenceHypothesis:
    hypothesis_id: str
    prior: float
    likelihood: float
    expected_free_energy: float


def active_inference(hypotheses: Sequence[InferenceHypothesis]) -> tuple[str,tuple[tuple[str,float],...]]:
    if (not isinstance(hypotheses,Sequence) or isinstance(hypotheses,(str,bytes))
        or not 1 <= len(hypotheses) <= 4096
        or any(not isinstance(h,InferenceHypothesis) or not _identifier(h.hypothesis_id)
            or not _finite_number(h.prior)
            or not 0<h.prior<=1
            or not _finite_number(h.likelihood)
            or not 0<=h.likelihood<=1
            or type(h.expected_free_energy) not in (int,float)
            or not _finite_number(h.expected_free_energy)
            for h in hypotheses)
        or len({h.hypothesis_id for h in hypotheses}) != len(hypotheses)):
        raise StageError("invalid inference hypotheses")
    weights=[h.prior*h.likelihood*math.exp(-max(-50,min(50,h.expected_free_energy))) for h in hypotheses]
    total=sum(weights)
    if not math.isfinite(total) or total<=0: raise StageError("posterior normalization failed")
    posterior=tuple(sorted(((h.hypothesis_id,w/total) for h,w in zip(hypotheses,weights)),
                           key=lambda x:x[0]))
    selected=min(hypotheses,key=lambda h:(h.expected_free_energy,h.hypothesis_id))
    return selected.hypothesis_id,posterior


def betti_zero(points: Sequence[Sequence[float]], threshold: float) -> int:
    """Connected-component count of a bounded thresholded Euclidean graph (beta_0)."""
    if (not _finite_number(threshold)
        or threshold < 0 or not isinstance(points,Sequence)
        or isinstance(points,(str,bytes)) or len(points)>1024):
        raise StageError("invalid topology input or point budget")
    normalized: list[tuple[float,...]]=[]
    for point in points:
        if (not isinstance(point,Sequence) or isinstance(point,(str,bytes))
            or not 1 <= len(point) <= 64
            or any(not _finite_number(value) for value in point)):
            raise StageError("invalid point cloud")
        normalized.append(tuple(float(value) for value in point))
    if normalized and len({len(point) for point in normalized})!=1:
        raise StageError("dimension mismatch")
    parent=list(range(len(normalized)))
    def root(index: int) -> int:
        while parent[index]!=index:
            parent[index]=parent[parent[index]]
            index=parent[index]
        return index
    for i in range(len(normalized)):
        for j in range(i+1,len(normalized)):
            distance=math.dist(normalized[i],normalized[j])
            if distance<=threshold:
                left=root(i); right=root(j)
                if left!=right: parent[max(left,right)]=min(left,right)
    return len({root(index) for index in range(len(normalized))})

def falsifiable_metric(observed: float, baseline: float, tolerance: float) -> bool:
    values=(observed,baseline,tolerance)
    return (all(_finite_number(value) for value in values)
            and tolerance>=0 and observed>baseline+tolerance)
