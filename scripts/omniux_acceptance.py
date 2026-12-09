#!/usr/bin/env python3
"""Fail-closed Stage 0.57 OmniUX engineering-simulation acceptance gate.

This gate verifies that the registered source and test bytes match the checked-out
Git HEAD, then executes the offline contract tests. It never contacts Figma,
executes generated frontend code, or publishes a release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any


REGISTERED_PATHS = (
    "scripts/omniux/__init__.py",
    "scripts/omniux/domain.py",
    "scripts/omniux/ports.py",
    "scripts/omniux/roadmap_status.py",
    "scripts/render_readme_roadmap.py",
    "README.md",
    "ROADMAP.md",
    "docs/ROADMAP_FULL_ECOSYSTEM_2026.md",
    "docs/roadmap/canonical_v11_inventory.json",
    "docs/roadmap/STAGE_CHANGELOG.md",
    "docs/audits/STAGE057_OMNIUX_SIMULATION_ACCEPTANCE_2026-12-09.md",
    "scripts/omniux/README.md",
    "scripts/omniux/infrastructure.py",
    "scripts/omniux/application.py",
    "scripts/omniux_acceptance.py",
    "scripts/tests/test_omniux_stage057.py",
    "scripts/tests/test_omniux_acceptance.py",
)
TEST_PATTERN = "test_omniux*.py"
MAX_TEST_SECONDS = 180


class AcceptanceError(RuntimeError):
    """The acceptance gate cannot prove the registered checkout."""


def _git(root: Path, args: list[str], input_bytes: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            input=input_bytes,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AcceptanceError("Git verification command failed or timed out") from exc
    if result.returncode != 0:
        raise AcceptanceError("Git verification failed: " + result.stderr.decode("utf-8", "replace")[:240])
    return result.stdout.strip()


def _safe_repo_file(root: Path, relative_path: str) -> Path:
    candidate = root / relative_path
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise AcceptanceError("registered source escaped repository root") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise AcceptanceError("symlink in registered source path: " + relative_path)
    if not candidate.is_file():
        raise AcceptanceError("registered source is missing: " + relative_path)
    resolved = candidate.resolve(strict=True)
    if root not in resolved.parents:
        raise AcceptanceError("registered source resolved outside repository")
    return resolved


def verify_source_tree(root: Path, expected_head: str | None = None) -> dict[str, Any]:
    """Bind every test result to exact bytes in HEAD; dirty sources are rejected."""
    root = root.resolve(strict=True)
    head = _git(root, ["rev-parse", "--verify", "HEAD"]).decode("ascii")
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise AcceptanceError("Git HEAD is not a canonical SHA-1 object id")
    if expected_head is not None and head != expected_head:
        raise AcceptanceError("checkout HEAD does not match the requested commit SHA")

    files: dict[str, dict[str, str]] = {}
    for relative_path in REGISTERED_PATHS:
        path = _safe_repo_file(root, relative_path)
        content = path.read_bytes()
        working_sha = _git(root, ["hash-object", "--stdin", "--no-filters"], content).decode("ascii")
        head_sha = _git(root, ["rev-parse", "--verify", f"HEAD:{relative_path}"]).decode("ascii")
        if working_sha != head_sha:
            raise AcceptanceError("working bytes differ from HEAD: " + relative_path)
        files[relative_path] = {
            "git_blob_sha": head_sha,
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    diff = subprocess.run(
        ["git", "diff", "--quiet", "HEAD", "--", *REGISTERED_PATHS],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if diff.returncode != 0:
        raise AcceptanceError("registered sources are modified or Git diff failed")
    return {"head_sha": head, "files": files}


def run_tests(root: Path) -> dict[str, Any]:
    started = time.monotonic()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "scripts/tests", "-p", TEST_PATTERN, "-v"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=MAX_TEST_SECONDS,
            check=False,
            env={**os.environ, "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AcceptanceError("OmniUX unit tests failed to start or timed out") from exc
    output = result.stdout.decode("utf-8", "replace")
    match = re.search(r"Ran\s+(\d+)\s+tests?\s+in\s+([0-9.]+)s", output)
    test_count = int(match.group(1)) if match else 0
    elapsed_ms = round((time.monotonic() - started) * 1000, 3)
    summary = output.splitlines()[-1] if output.splitlines() else ""
    if result.returncode != 0 or test_count <= 0 or not summary.startswith("OK"):
        raise AcceptanceError(
            "OmniUX test suite did not pass; test_count=" + str(test_count)
            + "; output=" + output[-5000:]
        )
    return {
        "status": "PASS",
        "test_count": test_count,
        "reported_seconds": float(match.group(2)),
        "wall_time_ms": elapsed_ms,
        "command": [sys.executable, "-m", "unittest", "discover", "-s", "scripts/tests", "-p", TEST_PATTERN, "-v"],
    }


def write_report(root: Path, report_path: Path, report: dict[str, Any]) -> None:
    root = root.resolve(strict=True)
    destination = report_path if report_path.is_absolute() else root / report_path
    parent = destination.parent.resolve(strict=True)
    if root not in parent.parents and parent != root:
        raise AcceptanceError("report path must remain inside repository")
    if destination.exists() and destination.is_symlink():
        raise AcceptanceError("report path must not be a symlink")
    payload = (json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, temporary_name = tempfile.mkstemp(prefix=".omniux-acceptance-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, destination)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--expected-head", default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        source_evidence = verify_source_tree(args.repo, args.expected_head)
        test_evidence = run_tests(args.repo.resolve(strict=True))
        report = {
            "schema_version": 1,
            "requirement_id": "0.57",
            "component": "OmniUX",
            "acceptance_status": "TESTED_ENGINEERING_SIMULATION",
            "simulation_status": "PASS",
            "branch_policy": "main_only",
            "head_sha": source_evidence["head_sha"],
            "source_files": source_evidence["files"],
            "tests": test_evidence,
            "deployment_type": "simulation_only",
            "production_approved": False,
            "release_admission": "DENY_EXTERNAL_RELEASE",
            "scope": [
                "strict tenant-bound design document and token import",
                "OAuth/scope/expiry-bound Figma fixture connector and deterministic fault simulation",
                "typed frontend IR and deterministic React/Svelte/Yew source generation",
                "responsive Auto Layout and software geometry rasterization",
                "WCAG contrast, semantic labels, alt text and target-size checks",
                "multi-viewport pixel diff with immutable baselines and explicit SHA compare-and-swap",
                "tenant-scoped idempotent SQLite artifact journal",
            ],
            "not_claimed": [
                "live Figma API or actual OAuth network handshake",
                "real browser DOM rendering or browser pixel snapshots",
                "Rust/TypeScript framework compiler execution",
                "WASM/WebGPU/Firecracker execution",
                "deployed frontend or external release approval",
            ],
            "wall_time_ms": round((time.monotonic() - started) * 1000, 3),
        }
        if args.report is not None:
            write_report(args.repo, args.report, report)
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))
        return 0
    except (AcceptanceError, OSError, ValueError) as exc:
        failure = {
            "schema_version": 1,
            "requirement_id": "0.57",
            "component": "OmniUX",
            "acceptance_status": "ENGINEERING_GATE_NO_GO",
            "simulation_status": "FAIL",
            "release_admission": "DENY",
            "production_approved": False,
            "error": str(exc)[:1024],
        }
        print(json.dumps(failure, sort_keys=True, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
