#!/usr/bin/env python3
"""Local content-addressed fleet evidence storage and artifact byte verification.

These operations establish byte integrity, not signer authenticity or execution.
The operator must control the source and archive parent directories.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
MAX_ARTIFACT_BYTES = 1024 * 1024 * 1024
BLOCK_BYTES = 1024 * 1024


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_regular(path: str | Path, limit: int, *, dir_fd: int | None = None,
                  retain: bool = False) -> tuple[str, int, bytes]:
    if type(limit) is not int or limit < 0:
        raise ValueError('invalid byte limit')
    if not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_NONBLOCK'):
        raise OSError('safe regular-file admission unavailable')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    digest = hashlib.sha256()
    size = 0
    chunks: list[bytes] = []
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('expected a regular file')
        if before.st_size > limit:
            raise ValueError('file exceeds byte limit')
        while True:
            block = stream.read(min(BLOCK_BYTES, limit - size + 1))
            if not block:
                break
            size += len(block)
            if size > limit:
                raise ValueError('file exceeds byte limit')
            digest.update(block)
            if retain:
                chunks.append(block)
        after = os.fstat(stream.fileno())
        if _identity(before) != _identity(after) or size != after.st_size:
            raise ValueError('file changed during read')
    return digest.hexdigest(), size, b''.join(chunks)


def archive_snapshot(source: Path, archive_dir: Path, expected: str | None = None) -> Path:
    """Preserve exact bytes without overwriting an existing archive entry.

    The archive directory must already exist. A failure after publication may
    leave an intact entry; retry verifies the entry and syncs the directory.
    """
    actual, _, raw = _read_regular(source, MAX_SNAPSHOT_BYTES, retain=True)
    if expected is not None and actual != expected:
        raise ValueError('source snapshot digest changed')
    if not hasattr(os, 'O_DIRECTORY'):
        raise OSError('safe archive directory admission unavailable')
    directory = os.open(archive_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    name = f'sha256-{actual}.json'
    temporary = f'.snapshot-{secrets.token_hex(16)}.tmp'
    created = False
    try:
        try:
            existing, _, existing_raw = _read_regular(name, MAX_SNAPSHOT_BYTES,
                                                       dir_fd=directory, retain=True)
        except FileNotFoundError:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            created = True
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fchmod(stream.fileno(), 0o400)
                os.fsync(stream.fileno())
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
            except FileExistsError:
                # A competing publisher may have created the same object.
                existing, _, existing_raw = _read_regular(name, MAX_SNAPSHOT_BYTES,
                                                           dir_fd=directory, retain=True)
                if existing != actual or existing_raw != raw:
                    raise ValueError('existing archive object does not match its content address')
        else:
            if existing != actual or existing_raw != raw:
                raise ValueError('existing archive object does not match its content address')
        if created:
            os.unlink(temporary, dir_fd=directory)
            created = False
        os.fsync(directory)
    finally:
        try:
            if created:
                os.unlink(temporary, dir_fd=directory)
        finally:
            os.close(directory)
    return archive_dir / name


def verify_artifact(path: Path, expected: str, *, max_bytes: int = MAX_ARTIFACT_BYTES) -> int:
    """Return verified byte count for a caller-supplied trusted SHA-256 digest."""
    if not isinstance(expected, str) or re.fullmatch(r'sha256:[0-9a-f]{64}', expected) is None:
        raise ValueError('invalid expected SHA-256 digest')
    actual, size, _ = _read_regular(path, max_bytes)
    if f'sha256:{actual}' != expected:
        raise ValueError('artifact SHA-256 mismatch')
    return size


def archive_artifact(source: Path, archive_dir: Path, expected: str, *,
                     max_bytes: int = MAX_ARTIFACT_BYTES) -> int:
    """Stream a verified copy to a non-overwriting local CAS object."""
    if not isinstance(expected, str) or re.fullmatch(r'sha256:[0-9a-f]{64}', expected) is None:
        raise ValueError('invalid expected SHA-256 digest')
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('invalid byte limit')
    directory = os.open(archive_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    name = expected.replace(':', '-')
    temporary = f'.artifact-{secrets.token_hex(16)}.tmp'
    created = False
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
                raise ValueError('invalid artifact type or size')
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            created = True
            digest = hashlib.sha256()
            size = 0
            with os.fdopen(fd, 'wb') as target:
                while block := stream.read(min(BLOCK_BYTES, max_bytes - size + 1)):
                    size += len(block)
                    if size > max_bytes:
                        raise ValueError('file exceeds byte limit')
                    digest.update(block)
                    target.write(block)
                after = os.fstat(stream.fileno())
                if _identity(before) != _identity(after) or size != after.st_size:
                    raise ValueError('file changed during read')
                if f'sha256:{digest.hexdigest()}' != expected:
                    raise ValueError('artifact SHA-256 mismatch')
                target.flush()
                os.fchmod(target.fileno(), 0o400)
                os.fsync(target.fileno())
        try:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        except FileExistsError:
            actual, existing_size, _ = _read_regular(name, max_bytes, dir_fd=directory)
            if f'sha256:{actual}' != expected or existing_size != size:
                raise ValueError('existing CAS object is corrupt')
        os.unlink(temporary, dir_fd=directory)
        created = False
        os.fsync(directory)
        return size
    finally:
        try:
            if created:
                os.unlink(temporary, dir_fd=directory)
        finally:
            os.close(directory)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    archive = commands.add_parser('archive')
    archive.add_argument('source', type=Path)
    archive.add_argument('archive_dir', type=Path)
    archive.add_argument('--expected-sha256')
    verify = commands.add_parser('verify-artifact')
    verify.add_argument('path', type=Path)
    verify.add_argument('expected')
    verify.add_argument('--max-bytes', type=int, default=MAX_ARTIFACT_BYTES)
    args = parser.parse_args()
    try:
        if args.command == 'archive':
            path = archive_snapshot(args.source, args.archive_dir, args.expected_sha256)
            print(json.dumps({'status': 'ARCHIVED_BYTES_ONLY', 'path': str(path)}))
        else:
            size = verify_artifact(args.path, args.expected, max_bytes=args.max_bytes)
            print(json.dumps({'status': 'PASS_ARTIFACT_BYTES_ONLY', 'bytes': size}))
    except (OSError, ValueError) as exc:
        print(f'fleet_evidence_storage: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
