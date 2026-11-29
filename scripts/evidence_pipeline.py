#!/usr/bin/env python3
"""Create and validate fail-closed evidence receipts for the agent fleet.

The collector records what is actually observable. It never upgrades a package
or stage to complete when a commit, build, test, digest, or receipt is missing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "docs/agents/agent_registry_111.json"
SWARMS = ROOT / "docs/agents/swarm_registry_33.json"
DEFAULT_OUT = ROOT / "docs/evidence/FLEET_EVIDENCE_BASELINE_2026-10-21.json"
MAX_JSON_BYTES = 4 * 1024 * 1024
REQUIRED = ("source_commit", "build_command", "build_result", "test_command", "test_result", "artifact_digest", "receipt_id")


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return f"sha256:{h.hexdigest()}"


def git_commit() -> tuple[str | None, str | None]:
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=True)
        return p.stdout.strip(), None
    except (OSError, subprocess.CalledProcessError) as exc:
        return None, str(exc)


def load_registry(path: Path) -> dict[str, Any]:
    record = read_evidence(path)
    if not isinstance(record, dict):
        raise ValueError("registry must be an object")
    return record


@contextmanager
def _writer_lock(out: Path) -> Iterator[None]:
    """Serialize cooperating local writers without a removable lock file."""
    if fcntl is None or not hasattr(os, "O_DIRECTORY"):
        raise OSError("safe evidence writer locking is unavailable on this platform")
    out.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(out.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(directory)


def _snapshot_version(out: Path) -> tuple[int, int, int, int, int, str] | None:
    """Bounded, nonblocking fingerprint; never follow a destination symlink."""
    try:
        fd = os.open(out, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("evidence destination must be a regular file")
        raw = stream.read(MAX_JSON_BYTES + 1)
        after = os.fstat(stream.fileno())
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("existing evidence exceeds size limit")
    def identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if identity(before) != identity(after) or len(raw) != after.st_size:
        raise ValueError("evidence changed during snapshot read")
    return (*identity(after), hashlib.sha256(raw).hexdigest())


def collect(out: Path, *, archive_dir: Path | None = None) -> dict[str, Any]:
    with _writer_lock(out):
        expected = _snapshot_version(out)
        if archive_dir is not None:
            if archive_dir.resolve() == out.parent.resolve():
                raise ValueError("archive directory must differ from output directory")
            if expected is not None:
                from fleet_evidence_storage import archive_snapshot
                archive_snapshot(out, archive_dir, expected[-1])
        return _collect_locked(out, expected)


def _collect_locked(out: Path, expected: tuple[int, int, int, int, int, str] | None) -> dict[str, Any]:
    agents = load_registry(AGENTS)
    swarms = load_registry(SWARMS)
    commit, commit_error = git_commit()
    agent_rows = []
    for item in agents["agents"]:
        agent_rows.append({
            "agent_id": item["agent_id"],
            "swarm_id": item["group_id"],
            "lifecycle": item.get("lifecycle", "DRAFT"),
            "deployment_status": item.get("deployment_status", "NOT_DEPLOYED"),
            "evidence_status": "PENDING_EVIDENCE",
            "source_commit": commit,
            "build_command": "NOT_RUN",
            "build_result": "NOT_RUN",
            "test_command": "NOT_RUN",
            "test_result": "NOT_RUN",
            "artifact_digest": None,
            "receipt_id": None,
            "blockers": ["agent build not executed", "agent tests not executed", "artifact digest missing", "independent receipt missing"],
        })
    swarm_rows = []
    for item in swarms["swarms"]:
        swarm_rows.append({
            "swarm_id": item["swarm_id"],
            "members": item["members"],
            "lifecycle": item.get("lifecycle", "DRAFT"),
            "evidence_status": "PENDING_EVIDENCE",
            "source_commit": commit,
            "build_command": "NOT_RUN",
            "build_result": "NOT_RUN",
            "test_command": "NOT_RUN",
            "test_result": "NOT_RUN",
            "artifact_digest": None,
            "receipt_id": None,
            "blockers": ["swarm health/build receipt missing"],
        })
    record = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PENDING_EVIDENCE",
        "truth_rule": "COMPLETE_VERIFIED requires source_commit, build, test, artifact_digest and receipt_id",
        "git": {"commit": commit, "error": commit_error},
        "counts": {"agents": len(agent_rows), "swarms": len(swarm_rows), "active_runtime_agents": agents.get("active_runtime_agent_count", 0), "active_runtime_swarms": swarms.get("active_runtime_swarm_count", 0)},
        "agents": agent_rows,
        "swarms": swarm_rows,
    }
    errors = validate(record)
    if errors:
        raise ValueError("invalid collected evidence: " + "; ".join(errors))
    _write_evidence_atomic(out, record, expected)
    return record


def _write_evidence_atomic(out: Path, record: dict[str, Any],
                           expected: tuple[int, int, int, int, int, str] | None) -> None:
    """Publish a complete snapshot; a post-replace sync error is not a rollback."""
    raw = (json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("evidence exceeds size limit")
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=out.parent, prefix=".evidence-",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if _snapshot_version(out) != expected:
            raise ValueError("evidence destination changed; refusing stale publication")
        os.replace(temporary, out)
        temporary = None
        if os.name == "posix":
            directory = os.open(out.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _present_text(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip())
            and value.strip().upper() not in {"NOT_RUN", "N/A", "NONE", "UNKNOWN", "PENDING", "BLOCKED", "FAIL"})


def _canonical_topology() -> tuple[dict[str, str], dict[str, set[str]]]:
    """Fleet v1 contract: groups 01-12 have four agents, 13-33 have three."""
    agent_groups: dict[str, str] = {}
    swarm_members: dict[str, set[str]] = {}
    index = 1
    for group in range(1, 34):
        members = set()
        for _ in range(4 if group <= 12 else 3):
            agent_id = f"OCAF-AGENT-{index:03d}"
            agent_groups[agent_id] = f"G{group:02d}"
            members.add(agent_id)
            index += 1
        swarm_members[f"OCAF-SWARM-{group:02d}"] = members
    return agent_groups, swarm_members


def validate(record: dict[str, Any]) -> list[str]:
    """Validate evidence structure only; never authenticate receipts or execute commands."""
    if not isinstance(record, dict):
        return ["record must be an object"]
    errors: list[str] = []
    if type(record.get("schema_version")) is not int or record["schema_version"] != 1:
        errors.append("unsupported evidence schema")
    status = record.get("status")
    if status not in ("PENDING_EVIDENCE", "COMPLETE_VERIFIED"):
        errors.append("invalid record evidence status")
    counts = record.get("counts")
    if not isinstance(counts, dict):
        return errors + ["counts must be an object"]
    agent_groups, swarm_members = _canonical_topology()
    for kind, identity, prefix, width, count in (
        ("agents", "agent_id", "OCAF-AGENT-", 3, 111),
        ("swarms", "swarm_id", "OCAF-SWARM-", 2, 33),
    ):
        rows = record.get(kind)
        if (type(counts.get(kind)) is not int or counts[kind] != count
                or not isinstance(rows, list) or len(rows) != count):
            errors.append(f"{kind} count is not exactly {count}")
            continue
        expected = {f"{prefix}{index:0{width}d}" for index in range(1, count + 1)}
        seen: set[str] = set()
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                errors.append(f"{kind}[{index}]: expected object")
                continue
            rid = row.get(identity)
            if not isinstance(rid, str) or rid not in expected or rid in seen:
                errors.append(f"{kind}[{index}]: unknown or duplicate identity")
                continue
            seen.add(rid)
            if kind == "agents":
                if row.get("swarm_id") != agent_groups[rid]:
                    errors.append(f"{rid}: canonical group mismatch")
            else:
                members = row.get("members")
                expected_members = swarm_members[rid]
                if (not isinstance(members, list) or len(members) != len(expected_members)
                        or not all(isinstance(member, str) for member in members)
                        or set(members) != expected_members):
                    errors.append(f"{rid}: canonical membership mismatch")
            row_status = row.get("evidence_status")
            if row_status not in ("PENDING_EVIDENCE", "COMPLETE_VERIFIED"):
                errors.append(f"{rid}: invalid evidence status")
            if status == "COMPLETE_VERIFIED" and row_status != "COMPLETE_VERIFIED":
                errors.append(f"{rid}: summary claims completion without completed row")
            if row_status != "COMPLETE_VERIFIED":
                continue
            for key in REQUIRED:
                if not _present_text(row.get(key)):
                    errors.append(f"{rid}: missing or invalid {key}")
            for key in ("build_result", "test_result"):
                if row.get(key) != "PASS":
                    errors.append(f"{rid}: {key} must be PASS")
            for key, pattern in (("source_commit", r"[0-9a-f]{40}"),
                                 ("artifact_digest", r"sha256:[0-9a-f]{64}")):
                value = row.get(key)
                if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
                    errors.append(f"{rid}: invalid {key}")
            if row.get("blockers") != []:
                errors.append(f"{rid}: completion requires empty blockers list")
        if seen != expected:
            errors.append(f"{kind}: canonical identity set mismatch")
    return errors


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("non-finite JSON constant")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def read_evidence(path: Path) -> Any:
    limit = MAX_JSON_BYTES
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("evidence exceeds size limit")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json,
                      parse_constant=_reject_constant, parse_float=_finite_float)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("collect", "validate"))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--archive-dir", type=Path, help="existing directory for previous snapshot bytes")
    args = parser.parse_args()
    if args.archive_dir is not None and args.command != "collect":
        parser.error("--archive-dir requires collect")
    if args.command == "collect":
        try:
            record = collect(args.output, archive_dir=args.archive_dir)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            print(f"evidence_pipeline: cannot collect evidence: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"status": record["status"], "agents": 111, "swarms": 33, "output": str(args.output)}, ensure_ascii=False))
        return 0
    try:
        record = read_evidence(args.output)
        errors = validate(record)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"evidence_pipeline: invalid input: {exc}", file=sys.stderr)
        return 1
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("evidence_pipeline: PASS_STRUCTURE_ONLY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
