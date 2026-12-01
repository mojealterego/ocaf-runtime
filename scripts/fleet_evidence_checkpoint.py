#!/usr/bin/env python3
"""Append-only ledger checkpoints with an independently pinned SHA-256 anchor."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile

MAX_ROWS = 10000
MAX_ENVELOPE = 65536
MAX_TOTAL_ENVELOPES = 64 * 1024**2
MAX_CHECKPOINT = 2 * 1024**2
HEX = re.compile(r'[0-9a-f]{64}')
RID = re.compile(r'[0-9a-f]{32}')
DOMAIN = b'OCAF-FLEET-CHECKPOINT-ROW-V1\0'


def _matches(value: object, pattern: re.Pattern) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                      allow_nan=False).encode('ascii')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate checkpoint key')
        result[key] = value
    return result


def _digest(raw: bytes) -> str:
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def _snapshot(path: Path, trust: str, max_rows: int) -> dict:
    if not _matches(trust, HEX) or type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError('invalid trust fingerprint or row limit')
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('ledger must be a regular file')
    with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        return _snapshot_connection(db, trust, max_rows)


def _snapshot_connection(db: sqlite3.Connection, trust: str, max_rows: int) -> dict:
    """Read the caller's existing transaction; do not open a second connection."""
    if not db.in_transaction:
        raise ValueError('checkpoint requires an active transaction')
    if not _matches(trust, HEX) or type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError('invalid trust fingerprint or row limit')
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
    db.execute('PRAGMA trusted_schema=OFF')
    tables = dict(db.execute("SELECT name,type FROM sqlite_master WHERE name IN ('trust','receipts','verified_files','retained_files')"))
    if not {'trust', 'receipts'} <= tables.keys() or any(v != 'table' for v in tables.values()):
        raise ValueError('invalid ledger tables')
    if db.execute('SELECT id,fingerprint FROM trust LIMIT 2').fetchall() != [(1, trust)]:
        raise ValueError('ledger trust fingerprint mismatch')
    rows = {}
    total = 0
    for rid, raw, admitted in db.execute('SELECT id,envelope,admitted_at FROM receipts ORDER BY id LIMIT ?', (max_rows + 1,)):
        if len(rows) >= max_rows:
            raise ValueError('checkpoint row limit exceeded')
        if not _matches(rid, RID) or rid in rows or not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_ENVELOPE or type(admitted) is not int or not 0 <= admitted <= 2**63 - 1:
            raise ValueError('invalid receipt row')
        total += len(raw)
        if total > MAX_TOTAL_ENVELOPES:
            raise ValueError('checkpoint envelope byte limit exceeded')
        rows[rid] = [_digest(raw), admitted, None, None]
    if 'verified_files' in tables:
        for rid, *sizes in db.execute('SELECT id,artifact_bytes,build_log_bytes,test_log_bytes FROM verified_files LIMIT ?', (max_rows + 1,)):
            if not _matches(rid, RID) or rid not in rows or rows[rid][2] is not None or any(type(n) is not int or not 0 <= n <= limit for n, limit in zip(sizes, (1024**3, 64*1024**2, 64*1024**2))):
                raise ValueError('invalid or orphan verified file row')
            rows[rid][2] = sizes
    if 'retained_files' in tables:
        for rid, store in db.execute('SELECT id,store_path FROM retained_files LIMIT ?', (max_rows + 1,)):
            if not _matches(rid, RID) or rid not in rows or rows[rid][2] is None or rows[rid][3] is not None or not isinstance(store, str) or not 1 <= len(store) <= 4096 or '\0' in store or not Path(store).is_absolute():
                raise ValueError('invalid or orphan retention row')
            rows[rid][3] = store
    return {'schema': 1, 'trust_fingerprint': trust,
            'rows': {rid: hashlib.sha256(DOMAIN + _json([rid, *values])).hexdigest()
                     for rid, values in rows.items()}}


def create_checkpoint(db_path: Path, output: Path, trust: str, *, max_rows: int = MAX_ROWS) -> dict:
    """Export a deterministic checkpoint; caller must independently retain its digest."""
    return _publish_snapshot(_snapshot(db_path, trust, max_rows), output)


def _publish_snapshot(snapshot: dict, output: Path) -> dict:
    raw = _json(snapshot)
    if len(raw) > MAX_CHECKPOINT:
        raise ValueError('checkpoint exceeds byte limit')
    directory = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix='.checkpoint-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        os.link(temporary.name, output.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        os.unlink(temporary.name, dir_fd=directory)
        temporary = None
        os.fsync(directory)
    finally:
        try:
            if temporary is not None:
                os.unlink(temporary.name, dir_fd=directory)
        finally:
            os.close(directory)
    return {'status': 'CHECKPOINT_CREATED', 'checkpoint_sha256': _digest(raw), 'receipts': len(snapshot['rows'])}


def _load_anchor(checkpoint: Path, expected: str, trust: str) -> dict:
    if not isinstance(expected, str) or not expected.startswith('sha256:') or not _matches(expected[7:], HEX):
        raise ValueError('independently trusted checkpoint digest required')
    fd = os.open(checkpoint, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('checkpoint must be a regular file')
        raw = stream.read(MAX_CHECKPOINT + 1)
    if len(raw) > MAX_CHECKPOINT or not hmac.compare_digest(_digest(raw), expected):
        raise ValueError('checkpoint digest mismatch or size limit exceeded')
    anchor = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(anchor, dict) or set(anchor) != {'schema', 'trust_fingerprint', 'rows'} or type(anchor['schema']) is not int or anchor['schema'] != 1 or anchor['trust_fingerprint'] != trust or not isinstance(anchor['rows'], dict) or len(anchor['rows']) > MAX_ROWS or any(not _matches(k, RID) or not _matches(v, HEX) for k, v in anchor['rows'].items()) or _json(anchor) != raw:
        raise ValueError('invalid checkpoint format or trust binding')
    return anchor


def _check_extension(anchor: dict, snapshot: dict) -> dict:
    for rid, digest in anchor['rows'].items():
        if snapshot['rows'].get(rid) != digest:
            raise ValueError(f'checkpoint rollback or mutation detected: {rid}')
    return {'status': 'PASS_CHECKPOINT_EXTENSION_ONLY', 'anchored_receipts': len(anchor['rows']),
            'new_receipts': len(snapshot['rows']) - len(anchor['rows'])}


def verify_checkpoint(db_path: Path, checkpoint: Path, expected: str, trust: str, *,
                      max_rows: int = MAX_ROWS) -> dict:
    """Require every anchored row to remain identical; new receipt IDs are allowed."""
    anchor = _load_anchor(checkpoint, expected, trust)
    return _check_extension(anchor, _snapshot(db_path, trust, max_rows))


def verify_checkpoint_transaction(db: sqlite3.Connection, checkpoint: Path, expected: str,
                                  trust: str, *, max_rows: int = MAX_ROWS) -> dict:
    """Admission caller must already hold BEGIN IMMEDIATE on this connection."""
    anchor = _load_anchor(checkpoint, expected, trust)
    return _check_extension(anchor, _snapshot_connection(db, trust, max_rows))


def advance_checkpoint(db_path: Path, previous: Path, expected: str, output: Path,
                       trust: str, *, max_rows: int = MAX_ROWS) -> dict:
    """Publish a successor of the pinned anchor using a single database snapshot."""
    anchor = _load_anchor(previous, expected, trust)
    snapshot = _snapshot(db_path, trust, max_rows)
    _check_extension(anchor, snapshot)
    result = _publish_snapshot(snapshot, output)
    return {**result, 'status': 'CHECKPOINT_ADVANCED', 'previous_checkpoint_sha256': expected}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('create', 'verify', 'advance'))
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--checkpoint', type=Path, required=True)
    parser.add_argument('--trust-fingerprint', required=True)
    parser.add_argument('--expected')
    parser.add_argument('--previous-checkpoint', type=Path)
    parser.add_argument('--max-rows', type=int, default=MAX_ROWS)
    args = parser.parse_args()
    try:
        if args.command != 'advance' and args.previous_checkpoint is not None:
            raise ValueError('--previous-checkpoint requires advance')
        if args.command == 'create':
            if args.expected is not None:
                raise ValueError('create does not accept an expected digest')
            result = create_checkpoint(args.db, args.checkpoint, args.trust_fingerprint, max_rows=args.max_rows)
        elif args.command == 'advance':
            if args.previous_checkpoint is None:
                raise ValueError('advance requires --previous-checkpoint')
            result = advance_checkpoint(args.db, args.previous_checkpoint, args.expected, args.checkpoint,
                                        args.trust_fingerprint, max_rows=args.max_rows)
        else:
            result = verify_checkpoint(args.db, args.checkpoint, args.expected, args.trust_fingerprint, max_rows=args.max_rows)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        print(f'fleet_evidence_checkpoint: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
