#!/usr/bin/env python3
"""Run the offline OCAF 0.58–0.60 engineering-simulation suites.

The runner requires main (or a main-branch GitHub Actions checkout), pins the
run to HEAD, rejects dirty tracked files, requires non-empty test suites, and
never reports native production readiness.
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
import time
from typing import Any

SUITES = (
    ("0.58", "OmniE2E", "test_omnie2e*.py"),
    ("0.59", "OmniForge", "test_omniforge*.py"),
    ("0.60", "OmniWeb", "test_omniweb*.py"),
    ("0.61", "OmniStudio", "test_omnistudio*.py"),
    ("0.62", "OmniDoc", "test_omnidoc*.py"),
    ("0.63", "OmniSec", "test_omnisec*.py"),
    ("0.64", "OmniGov", "test_omnigov*.py"),
    ("0.65", "OmniFin", "test_omnifin*.py"),
)
SOURCE_FILES = (
    "scripts/omnie2e_gate.py",
    "scripts/omnie2e_sim.py",
    "scripts/omniforge_sim.py",
    "scripts/omniweb_sim.py",
    "scripts/run_engineering_simulations.py",
    "scripts/omnistudio_sim.py",
    "scripts/omnidoc_sim.py",
    "scripts/omnisec_sim.py",
    "scripts/omnigov_sim.py",
    "scripts/omnifin_sim.py",
)
SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
TEST_SUMMARY_RE = re.compile(r"Ran\s+(\d+)\s+tests?\s+in\s+([0-9.]+)s")
SECRET_RE = re.compile(r"(?i)(token|secret|password|authorization)\s*[:=]\s*[^\s,;]+")


class RunnerError(RuntimeError):
    """The local suite cannot prove the requested checkout."""


def git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=15, check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RunnerError("git preflight failed or timed out") from exc
    if result.returncode:
        raise RunnerError("git preflight failed: " + result.stderr[:240])
    return result.stdout.strip()


def validate_checkout(root: Path, expected_head: str | None) -> tuple[str, str]:
    root = root.resolve(strict=True)
    if not (root / ".git").exists():
        raise RunnerError("repository checkout is required")
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    github_ref = os.environ.get("GITHUB_REF", "")
    if branch != "main" and not (branch == "HEAD" and github_ref == "refs/heads/main"):
        raise RunnerError("stage simulations may run only from main")
    head = git(root, "rev-parse", "--verify", "HEAD")
    if not SHA_RE.fullmatch(head):
        raise RunnerError("HEAD is not a full Git object id")
    if expected_head is not None:
        if not SHA_RE.fullmatch(expected_head) or head != expected_head:
            raise RunnerError("HEAD does not match expected commit SHA")
    status = git(root, "status", "--porcelain", "--untracked-files=all")
    if status:
        raise RunnerError("tracked working-tree changes detected; commit or restore before acceptance")
    for relative in SOURCE_FILES:
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise RunnerError("required simulation source missing or symlinked: " + relative)
    return branch, head


def run_suite(root: Path, stage_id: str, component: str, pattern: str) -> dict[str, Any]:
    command = [
        sys.executable, "-m", "unittest", "discover",
        "-s", "scripts/tests", "-p", pattern, "-v",
    ]
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=180, check=False,
            env={**os.environ, "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RunnerError(f"{component} test suite failed to start or timed out") from exc
    elapsed_ms = round((time.monotonic() - started) * 1000, 3)
    output = result.stdout.decode("utf-8", "replace")
    match = TEST_SUMMARY_RE.search(output)
    count = int(match.group(1)) if match else 0
    summary = output.splitlines()[-1] if output.splitlines() else ""
    passed = result.returncode == 0 and count > 0 and summary == "OK"
    record: dict[str, Any] = {
        "stage_id": stage_id,
        "component": component,
        "status": "PASS" if passed else "FAIL",
        "test_count": count,
        "elapsed_ms": elapsed_ms,
        "command": command,
        "output_sha256": hashlib.sha256(result.stdout).hexdigest(),
    }
    if match:
        record["reported_seconds"] = float(match.group(2))
    if not passed:
        sanitized = SECRET_RE.sub(r"\1=[REDACTED]", output)
        record["failure_excerpt"] = sanitized[-3000:]
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--expected-head", default=os.environ.get("GITHUB_SHA"))
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        root = args.root.resolve(strict=True)
        branch, head = validate_checkout(root, args.expected_head)
        suites = [run_suite(root, *spec) for spec in SUITES]
        total = sum(item["test_count"] for item in suites)
        all_passed = all(item["status"] == "PASS" for item in suites)
        report = {
            "schema_version": 1,
            "stages": ["0.58", "0.59", "0.60", "0.61", "0.62", "0.63", "0.64", "0.65"],
            "branch": branch,
            "head_sha": head,
            "status": "PASS" if all_passed else "FAIL",
            "test_count": total,
            "suites": suites,
            "verification_type": "LOCAL_OFFLINE_ENGINEERING_SIMULATION",
            "native_builds_verified": False,
            "live_external_services_verified": False,
            "production_approved": False,
            "release_admission": "DENY_EXTERNAL_RELEASE",
            "wall_time_ms": round((time.monotonic() - started) * 1000, 3),
        }
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))
        return 0 if all_passed else 2
    except (RunnerError, OSError, ValueError) as exc:
        print(json.dumps({
            "schema_version": 1,
            "stages": ["0.58", "0.59", "0.60", "0.61", "0.62", "0.63", "0.64", "0.65"],
            "status": "NO_GO",
            "production_approved": False,
            "release_admission": "DENY",
            "error": str(exc)[:1024],
        }, sort_keys=True, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
