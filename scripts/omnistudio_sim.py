"""OmniStudio 0.61: bounded media DAG, rights, provider and sync simulation.

The module is offline-first and provider-neutral. Deterministic providers create
fixture bytes only; no external model, codec, storage or paid media service is
called by this implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import threading
from typing import Protocol, Any


class StudioError(ValueError):
    """Media workflow, rights, budget or provider contract denied."""


@dataclass(frozen=True)
class MediaTask:
    task_id: str
    media_type: str
    provider_id: str
    provider_version: str
    prompt_digest: str
    dependencies: tuple[str, ...]
    cost_units: int
    max_retries: int


@dataclass(frozen=True)
class RightsGrant:
    tenant_id: str
    owner_id: str
    license_id: str
    consent_ref: str
    media_types: tuple[str, ...]
    operations: tuple[str, ...]
    valid_until_unix: int
    source_digest: str


@dataclass(frozen=True)
class MediaArtifact:
    content: bytes
    media_type: str
    provider_id: str
    provider_version: str


@dataclass(frozen=True)
class StudioRoleContract:
    role_id: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class SyncTrack:
    track_id: str
    media_type: str
    start_ms: int
    duration_ms: int


class MediaProvider(Protocol):
    provider_id: str
    provider_version: str

    def render(self, task: MediaTask, attempt: int) -> MediaArtifact:
        """Return fixture or real provider output through a bounded adapter."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_TYPES = {"image", "audio", "video"}
_ALLOWED_OPERATIONS = {"generate", "transform", "transcribe", "align"}
_STUDIO_ROLE_CAPABILITIES = {
    "Rezyser_Wizualny": frozenset({"plan_media_dag", "generate_media", "align_tracks", "enforce_rights"})
}


def validate_studio_role(contract: StudioRoleContract) -> None:
    if not isinstance(contract, StudioRoleContract):
        raise StudioError("typed Rezyser_Wizualny role contract required")
    _id(contract.role_id, "studio role")
    if contract.role_id not in _STUDIO_ROLE_CAPABILITIES:
        raise StudioError("unknown OmniStudio role")
    if (not isinstance(contract.capabilities, tuple)
            or not all(isinstance(item, str) for item in contract.capabilities)
            or not set(contract.capabilities).issubset(_STUDIO_ROLE_CAPABILITIES[contract.role_id])):
        raise StudioError("OmniStudio role attempted unauthorized capability delegation")
    required = _STUDIO_ROLE_CAPABILITIES[contract.role_id]
    if set(contract.capabilities) != set(required):
        raise StudioError("OmniStudio role contract is incomplete")


def _id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise StudioError(f"invalid {field}")
    return value


def _digest(value: str, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise StudioError(f"{field} must be a lowercase SHA-256 digest")
    return value


def validate_graph(tasks: tuple[MediaTask, ...]) -> tuple[MediaTask, ...]:
    if not isinstance(tasks, tuple) or not 1 <= len(tasks) <= 64:
        raise StudioError("media DAG must contain 1..64 tasks")
    by_id: dict[str, MediaTask] = {}
    for task in tasks:
        if not isinstance(task, MediaTask):
            raise StudioError("every DAG element must be a MediaTask")
        _id(task.task_id, "task_id")
        _id(task.provider_id, "provider_id")
        _id(task.provider_version, "provider_version")
        _digest(task.prompt_digest, "prompt_digest")
        if not isinstance(task.media_type, str) or task.media_type not in _MEDIA_TYPES:
            raise StudioError("unsupported media type")
        if isinstance(task.cost_units, bool) or not isinstance(task.cost_units, int) or not 0 <= task.cost_units <= 2**63 - 1:
            raise StudioError("task cost must fit signed 64-bit non-negative units")
        if isinstance(task.max_retries, bool) or not isinstance(task.max_retries, int) or not 0 <= task.max_retries <= 5:
            raise StudioError("retry count outside 0..5")
        if (not isinstance(task.dependencies, tuple)
                or not all(isinstance(item, str) and _ID.fullmatch(item) for item in task.dependencies)
                or len(set(task.dependencies)) != len(task.dependencies)):
            raise StudioError("dependencies must be unique valid task identifiers")
        if task.task_id in by_id:
            raise StudioError("duplicate task id")
        by_id[task.task_id] = task
    indegree = {key: 0 for key in by_id}
    outgoing = {key: [] for key in by_id}
    for task in tasks:
        for dependency in task.dependencies:
            if dependency not in by_id:
                raise StudioError("unknown DAG dependency: " + dependency)
            if dependency == task.task_id:
                raise StudioError("self dependency is not allowed")
            indegree[task.task_id] += 1
            outgoing[dependency].append(task.task_id)
    ready = sorted(key for key, count in indegree.items() if count == 0)
    ordered: list[MediaTask] = []
    while ready:
        current = ready.pop(0)
        ordered.append(by_id[current])
        for child in sorted(outgoing[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
                ready.sort()
    if len(ordered) != len(tasks):
        raise StudioError("media DAG contains a cycle")
    return tuple(ordered)


def validate_rights(grant: RightsGrant, tenant_id: str, media_type: str,
                    operation: str, now_unix: int) -> None:
    if not isinstance(grant, RightsGrant):
        raise StudioError("a typed rights grant is required")
    _id(grant.tenant_id, "rights tenant_id")
    _id(grant.owner_id, "rights owner_id")
    _id(grant.license_id, "license_id")
    _id(grant.consent_ref, "consent_ref")
    _digest(grant.source_digest, "rights source_digest")
    if (not isinstance(grant.media_types, tuple) or not grant.media_types
            or not all(isinstance(item, str) for item in grant.media_types)
            or not set(grant.media_types).issubset(_MEDIA_TYPES)):
        raise StudioError("invalid rights media type set")
    if (not isinstance(grant.operations, tuple) or not grant.operations
            or not all(isinstance(item, str) for item in grant.operations)
            or not set(grant.operations).issubset(_ALLOWED_OPERATIONS)):
        raise StudioError("invalid rights operation set")
    if grant.tenant_id != tenant_id:
        raise StudioError("cross-tenant rights grant denied")
    if not isinstance(media_type, str) or not isinstance(operation, str):
        raise StudioError("requested media operation must be text")
    if media_type not in grant.media_types or operation not in grant.operations:
        raise StudioError("license does not grant requested media operation")
    if grant.license_id == "UNKNOWN" or not grant.consent_ref.strip():
        raise StudioError("license or explicit consent reference missing")
    if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
        raise StudioError("trusted clock value is invalid")
    if isinstance(grant.valid_until_unix, bool) or not isinstance(grant.valid_until_unix, int):
        raise StudioError("rights grant expiry must be an integer timestamp")
    if grant.valid_until_unix <= now_unix:
        raise StudioError("rights grant expired")


class DeterministicMediaProvider:
    """Offline provider fixture with deterministic transient-failure injection."""

    def __init__(self, provider_id: str, provider_version: str,
                 transient_failures: int = 0) -> None:
        self.provider_id = _id(provider_id, "provider_id")
        self.provider_version = _id(provider_version, "provider_version")
        if isinstance(transient_failures, bool) or not isinstance(transient_failures, int) or not 0 <= transient_failures <= 5:
            raise StudioError("transient failure count outside 0..5")
        self._transient_failures = transient_failures
        self.calls = 0
        self._lock = threading.Lock()

    def render(self, task: MediaTask, attempt: int) -> MediaArtifact:
        with self._lock:
            self.calls += 1
            if attempt < self._transient_failures:
                raise TimeoutError("simulated transient provider timeout")
        if task.provider_id != self.provider_id or task.provider_version != self.provider_version:
            raise StudioError("provider identity/version mismatch")
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
            raise StudioError("invalid provider attempt")
        fixture = {
            "task_id": task.task_id,
            "media_type": task.media_type,
            "provider_id": self.provider_id,
            "provider_version": self.provider_version,
            "prompt_digest": task.prompt_digest,
            "attempt": attempt,
            "artifact_kind": "SIMULATED_MEDIA_FIXTURE",
        }
        raw = json.dumps(fixture, sort_keys=True, separators=(",", ":")).encode()
        return MediaArtifact(raw, task.media_type, self.provider_id, self.provider_version)


def validate_sync(tracks: tuple[SyncTrack, ...], tolerance_ms: int = 40) -> dict[str, Any]:
    if not isinstance(tracks, tuple) or not 2 <= len(tracks) <= 16:
        raise StudioError("audio/video sync requires 2..16 tracks")
    if isinstance(tolerance_ms, bool) or not isinstance(tolerance_ms, int) or not 0 <= tolerance_ms <= 500:
        raise StudioError("sync tolerance outside 0..500 ms")
    ids: set[str] = set()
    for track in tracks:
        if not isinstance(track, SyncTrack):
            raise StudioError("invalid synchronization track")
        _id(track.track_id, "track_id")
        if track.track_id in ids:
            raise StudioError("duplicate track id")
        ids.add(track.track_id)
        if not isinstance(track.media_type, str) or track.media_type not in {"audio", "video"}:
            raise StudioError("only audio and video tracks may be synchronized")
        for value in (track.start_ms, track.duration_ms):
            if isinstance(value, bool) or not isinstance(value, int):
                raise StudioError("track times must be integer milliseconds")
        if track.start_ms < 0 or track.duration_ms <= 0 or track.duration_ms > 24 * 60 * 60 * 1000:
            raise StudioError("track timing outside bounds")
    if {track.media_type for track in tracks} != {"audio", "video"}:
        raise StudioError("both audio and video tracks are required")
    start_times = [track.start_ms for track in tracks]
    start_drift = max(start_times) - min(start_times)
    if start_drift > tolerance_ms:
        raise StudioError("audio/video start drift exceeds tolerance")
    ends = [track.start_ms + track.duration_ms for track in tracks]
    duration_drift = max(ends) - min(ends)
    if duration_drift > tolerance_ms * 10:
        raise StudioError("audio/video end drift exceeds tolerance")
    return {
        "status": "PASS",
        "track_count": len(tracks),
        "start_drift_ms": start_drift,
        "end_drift_ms": duration_drift,
        "tolerance_ms": tolerance_ms,
        "simulation_only": True,
    }


class MediaOrchestrator:
    """Tenant-scoped, bounded DAG runner with deterministic retries and replay."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._receipts: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}

    def run(self, tenant_id: str, graph_id: str, tasks: tuple[MediaTask, ...],
            rights: tuple[RightsGrant, ...], providers: dict[str, MediaProvider],
            budget_units: int, now_unix: int,
            role_contract: StudioRoleContract | None = None) -> dict[str, Any]:
        _id(tenant_id, "tenant_id")
        validate_studio_role(role_contract or StudioRoleContract(
            "Rezyser_Wizualny", ("plan_media_dag", "generate_media", "align_tracks", "enforce_rights")
        ))
        _id(graph_id, "graph_id")
        ordered = validate_graph(tasks)
        if isinstance(budget_units, bool) or not isinstance(budget_units, int) or budget_units < 0:
            raise StudioError("budget must be a non-negative integer")
        total_cost = sum(task.cost_units for task in ordered)
        if total_cost > 2**63 - 1:
            raise StudioError("total media workflow cost exceeds signed 64-bit range")
        if total_cost > budget_units:
            raise StudioError("media workflow exceeds tenant budget")
        if not isinstance(rights, tuple) or not rights or not all(isinstance(grant, RightsGrant) for grant in rights):
            raise StudioError("a non-empty tuple of typed rights grants is required")
        if not isinstance(providers, dict) or not providers:
            raise StudioError("a non-empty provider registry is required")
        if isinstance(now_unix, bool) or not isinstance(now_unix, int) or now_unix <= 0:
            raise StudioError("trusted current time is required")
        for grant in rights:
            validate_rights_record = (
                isinstance(grant.media_types, tuple) and bool(grant.media_types)
                and all(isinstance(item, str) and item in _MEDIA_TYPES for item in grant.media_types)
                and isinstance(grant.operations, tuple) and bool(grant.operations)
                and all(isinstance(item, str) and item in _ALLOWED_OPERATIONS for item in grant.operations)
            )
            if not validate_rights_record:
                raise StudioError("rights grant contains invalid media types or operations")
            _id(grant.license_id, "license_id")
            _id(grant.owner_id, "rights owner_id")
            _id(grant.consent_ref, "consent_ref")
            _digest(grant.source_digest, "rights source_digest")
            if grant.tenant_id != tenant_id:
                raise StudioError("cross-tenant rights grant denied")
            if (isinstance(grant.valid_until_unix, bool)
                    or not isinstance(grant.valid_until_unix, int)
                    or grant.valid_until_unix <= now_unix):
                raise StudioError("rights grant expiry invalid or expired")
        grants = {grant.license_id: grant for grant in rights}
        if len(grants) != len(rights):
            raise StudioError("duplicate license grant identifiers are not allowed")
        rights_by_task: dict[str, RightsGrant] = {}
        providers_by_task: dict[str, MediaProvider] = {}
        for task in ordered:
            matching_rights = [
                grant for grant in rights
                if task.media_type in grant.media_types and "generate" in grant.operations
            ]
            if len(matching_rights) != 1:
                raise StudioError("exactly one matching rights grant is required")
            grant = matching_rights[0]
            validate_rights(grant, tenant_id, task.media_type, "generate", now_unix)
            rights_by_task[task.task_id] = grant
            candidates = [
                provider for provider in providers.values()
                if getattr(provider, "provider_id", None) == task.provider_id
            ]
            if len(candidates) != 1:
                raise StudioError("provider must be uniquely registered")
            provider = candidates[0]
            if getattr(provider, "provider_version", None) != task.provider_version:
                raise StudioError("provider version is not pinned")
            providers_by_task[task.task_id] = provider
        graph_payload = {
            "tasks": [
                {"id": t.task_id, "type": t.media_type, "provider": t.provider_id,
                 "version": t.provider_version, "prompt": t.prompt_digest,
                 "deps": list(t.dependencies), "cost": t.cost_units, "retries": t.max_retries}
                for t in ordered
            ],
            "rights": [
                {"task_id": task.task_id, "license_id": rights_by_task[task.task_id].license_id,
                 "owner_id": rights_by_task[task.task_id].owner_id,
                 "consent_ref": rights_by_task[task.task_id].consent_ref,
                 "valid_until_unix": rights_by_task[task.task_id].valid_until_unix,
                 "source_digest": rights_by_task[task.task_id].source_digest}
                for task in ordered
            ],
            "role_id": role_contract.role_id if role_contract is not None else "Rezyser_Wizualny",
            "role_capabilities": list(role_contract.capabilities) if role_contract is not None
                                 else ["plan_media_dag", "generate_media", "align_tracks", "enforce_rights"],
        }
        graph_digest = hashlib.sha256(json.dumps(
            graph_payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        key = (tenant_id, graph_id)
        with self._lock:
            existing = self._receipts.get(key)
            if existing is not None:
                if existing[0] != graph_digest:
                    raise StudioError("graph idempotency key reused for different graph or rights")
                return json.loads(json.dumps(existing[1]))
            artifacts: list[dict[str, Any]] = []
            for task in ordered:
                provider = providers_by_task[task.task_id]
                matching_grant = rights_by_task[task.task_id]
                last_error = "provider did not return an artifact"
                for attempt in range(task.max_retries + 1):
                    try:
                        artifact = provider.render(task, attempt)
                        break
                    except TimeoutError:
                        last_error = "provider transient timeout"
                    except Exception as exc:
                        raise StudioError("provider adapter failed: " + type(exc).__name__) from exc
                else:
                    raise StudioError(last_error)
                if (not isinstance(artifact, MediaArtifact) or not isinstance(artifact.content, bytes)
                        or not 1 <= len(artifact.content) <= 16 * 1024 * 1024
                        or artifact.media_type != task.media_type
                        or artifact.provider_id != task.provider_id
                        or artifact.provider_version != task.provider_version):
                    raise StudioError("provider returned invalid artifact contract")
                artifacts.append({
                    "task_id": task.task_id,
                    "media_type": task.media_type,
                    "provider_id": task.provider_id,
                    "provider_version": task.provider_version,
                    "artifact_sha256": hashlib.sha256(artifact.content).hexdigest(),
                    "bytes": len(artifact.content),
                    "artifact_kind": "SIMULATED_MEDIA_FIXTURE",
                    "rights_license_id": matching_grant.license_id,
                    "consent_ref": matching_grant.consent_ref,
                })
            receipt = {
                "stage_id": "0.61",
                "component": "OmniStudio",
                "status": "PASS",
                "graph_id": graph_id,
                "tenant_id": tenant_id,
                "graph_sha256": graph_digest,
                "task_order": [task.task_id for task in ordered],
                "total_cost_units": total_cost,
                "artifacts": artifacts,
                "provider_execution": "DETERMINISTIC_FIXTURE",
                "role_id": "Rezyser_Wizualny",
                "deployment_type": "simulation_only",
                "production_approved": False,
                "external_media_generation": "NOT_PERFORMED",
            }
            self._receipts[key] = (graph_digest, receipt)
            return json.loads(json.dumps(receipt))
