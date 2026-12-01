#!/usr/bin/env python3
"""Offline, digest-bound local CAS repair; stop all other CAS writers first."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import BinaryIO

MAX_BYTES = 1024**3
BLOCK = 1024**2


def _version(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _scan(path: Path | str, limit: int, *, directory: int | None = None,
          target: BinaryIO | None = None) -> tuple[str, os.stat_result]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError('invalid recovery input type or size')
        digest = hashlib.sha256()
        size = 0
        while block := stream.read(min(BLOCK, limit - size + 1)):
            size += len(block)
            if size > limit:
                raise ValueError('recovery byte limit exceeded')
            digest.update(block)
            if target is not None:
                target.write(block)
        after = os.fstat(stream.fileno())
        if _version(before) != _version(after) or size != after.st_size:
            raise ValueError('recovery input changed during read')
        return digest.hexdigest(), after


def recover_object(cas_dir: Path, backup: Path, expected: str, *,
                   repair_corrupt: bool = False, max_bytes: int = MAX_BYTES) -> dict:
    """Restore one operator-authorized digest from a verified independent copy.

    Other CAS writers must be stopped; the advisory lock serializes recovery only.
    Directory and ancestors must be trusted and stable. Existing corrupt bytes
    are kept as a hard-linked quarantine inode before replacing the canonical name.
    """
    if not isinstance(expected, str) or re.fullmatch(r'sha256:[0-9a-f]{64}', expected) is None:
        raise ValueError('invalid expected SHA-256 digest')
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES or type(repair_corrupt) is not bool:
        raise ValueError('invalid recovery limits or repair mode')
    digest = expected[7:]
    name = 'sha256-' + digest
    directory = os.open(cas_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = '.recovery-' + secrets.token_hex(16)
    quarantine = None
    created = False
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            current, original = _scan(name, max_bytes, directory=directory)
        except FileNotFoundError:
            original = None
        else:
            if current == digest:
                os.fsync(directory)
                return {'status': 'ALREADY_VALID', 'digest': expected, 'bytes': original.st_size}
            if not repair_corrupt:
                raise ValueError('corrupt object requires explicit repair authorization')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        created = True
        with os.fdopen(fd, 'wb') as target:
            actual, copied = _scan(backup, max_bytes, target=target)
            if actual != digest:
                raise ValueError('backup SHA-256 mismatch')
            target.flush()
            os.fchmod(target.fileno(), 0o400)
            os.fsync(target.fileno())
        if original is None:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
            status = 'RESTORED_MISSING'
        else:
            if _version(os.stat(name, dir_fd=directory, follow_symlinks=False)) != _version(original):
                raise ValueError('canonical object changed before quarantine')
            quarantine = '.corrupt-' + digest + '-' + secrets.token_hex(16)
            os.link(name, quarantine, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
            linked = os.stat(quarantine, dir_fd=directory, follow_symlinks=False)
            if _version(linked)[:-1] != _version(original)[:-1]:
                raise ValueError('quarantine object changed')
            fd = os.open(quarantine, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                if _version(os.fstat(fd)) != _version(linked):
                    raise ValueError('quarantine object changed before sync')
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)
            if any(_version(os.stat(entry, dir_fd=directory, follow_symlinks=False)) != _version(linked)
                   for entry in (name, quarantine)):
                raise ValueError('canonical or quarantine object changed before repair')
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            created = False
            status = 'RESTORED_CORRUPT'
        if created:
            os.unlink(temporary, dir_fd=directory)
            created = False
        os.fsync(directory)
        result = {'status': status, 'digest': expected, 'bytes': copied.st_size}
        if quarantine is not None:
            result['quarantine'] = quarantine
        return result
    finally:
        try:
            if created:
                os.unlink(temporary, dir_fd=directory)
        finally:
            os.close(directory)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cas-dir', type=Path, required=True)
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--expected', required=True)
    parser.add_argument('--repair-corrupt', action='store_true')
    parser.add_argument('--max-bytes', type=int, default=MAX_BYTES)
    args = parser.parse_args()
    try:
        result = recover_object(args.cas_dir, args.backup, args.expected,
                                repair_corrupt=args.repair_corrupt, max_bytes=args.max_bytes)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError) as exc:
        print(f'fleet_evidence_recovery: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
