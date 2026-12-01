#!/usr/bin/env python3
"""Read-only audit of local retained fleet evidence; not execution certification."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

from fleet_evidence_receipts import MAX_LOG_BYTES, _policy, _read, _verify, decode_document
from fleet_evidence_storage import MAX_ARTIFACT_BYTES, _read_regular

MAX_RECEIPTS = 10000
MAX_ENTRIES = 100000
MAX_BYTES = 16 * 1024**3
OBJECT = re.compile(r'sha256-[0-9a-f]{64}')


def audit(db_path: Path, policy: dict, cas_dir: Path, *,
          max_receipts: int = MAX_RECEIPTS, max_bytes: int = MAX_BYTES,
          max_entries: int = MAX_ENTRIES) -> dict:
    """Audit one ledger and one operator-selected store, without deleting anything."""
    for value, maximum in ((max_receipts, MAX_RECEIPTS), (max_bytes, MAX_BYTES),
                           (max_entries, MAX_ENTRIES)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError('invalid audit resource limit')
    fingerprint = _policy(policy)
    if not stat.S_ISREG(db_path.lstat().st_mode):
        raise ValueError('receipt database must be a regular file')
    directory = os.open(cas_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with closing(sqlite3.connect(db_path.absolute().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            if db.execute('SELECT id, fingerprint FROM trust LIMIT 2').fetchall() != [(1, fingerprint)]:
                raise ValueError('receipt ledger trust policy mismatch')
            tables = dict(db.execute("SELECT name, type FROM sqlite_master WHERE name IN ('receipts','verified_files','retained_files')"))
            if tables.get('receipts') != 'table' or any(kind != 'table' for kind in tables.values()):
                raise ValueError('invalid receipt ledger tables')
            if 'retained_files' in tables and 'verified_files' not in tables:
                raise ValueError('retention metadata without verified files table')
            if 'verified_files' in tables and db.execute('SELECT 1 FROM verified_files v LEFT JOIN receipts r ON r.id=v.id WHERE r.id IS NULL LIMIT 1').fetchone():
                raise ValueError('orphan verified files metadata')
            if 'retained_files' in tables and db.execute('SELECT 1 FROM retained_files c LEFT JOIN verified_files v ON v.id=c.id WHERE v.id IS NULL LIMIT 1').fetchone():
                raise ValueError('orphan retention metadata')
            verified = 'verified_files' if 'verified_files' in tables else '(SELECT NULL id, NULL artifact_bytes, NULL build_log_bytes, NULL test_log_bytes WHERE 0)'
            retained = 'retained_files' if 'retained_files' in tables else '(SELECT NULL id, NULL store_path WHERE 0)'
            rows = db.execute(f'SELECT r.id,r.envelope,r.admitted_at,v.id,v.artifact_bytes,v.build_log_bytes,v.test_log_bytes,c.id,c.store_path FROM receipts r LEFT JOIN {verified} v ON v.id=r.id LEFT JOIN {retained} c ON c.id=r.id ORDER BY r.id LIMIT ?', (max_receipts + 1,))
            seen: set[str] = set()
            objects: dict[str, int] = {}
            total_bytes = retained_count = unretained_count = 0
            for rid, raw, admitted_at, vid, artifact_size, build_size, test_size, cid, store in rows:
                if len(seen) >= max_receipts:
                    raise ValueError('receipt audit limit exceeded')
                envelope = decode_document(raw)
                payload = envelope.get('payload')
                if not isinstance(payload, dict) or not isinstance(rid, str) or rid != payload.get('receipt_id') or rid in seen:
                    raise ValueError('invalid or duplicate ledger receipt identity')
                _, canonical = _verify(policy, envelope, component=payload.get('component'),
                                       source_commit=payload.get('source_commit'), now=admitted_at)
                if raw != canonical:
                    raise ValueError('noncanonical stored receipt')
                seen.add(rid)
                fields = (('artifact_digest', artifact_size, MAX_ARTIFACT_BYTES),
                          ('build_log_digest', build_size, MAX_LOG_BYTES),
                          ('test_log_digest', test_size, MAX_LOG_BYTES))
                if vid is not None and any(type(size) is not int or not 0 <= size <= limit for _, size, limit in fields):
                    raise ValueError('invalid verified file size metadata')
                if cid is None:
                    unretained_count += 1
                    continue
                if vid != rid or cid != rid or store != str(cas_dir.absolute()):
                    raise ValueError('retention identity or store binding mismatch')
                for field, expected_size, limit in fields:
                    digest = payload[field]
                    name = digest.replace(':', '-')
                    if name not in objects:
                        if expected_size > max_bytes - total_bytes:
                            raise ValueError('byte audit limit exceeded')
                        actual, size, _ = _read_regular(name, min(limit, max_bytes - total_bytes), dir_fd=directory)
                        if 'sha256:' + actual != digest or size != expected_size:
                            raise ValueError(f'CAS integrity mismatch for {rid}: {field}')
                        objects[name] = size
                        total_bytes += size
                    elif objects[name] != expected_size:
                        raise ValueError('inconsistent deduplicated object size')
                retained_count += 1
            candidates = other_entries = 0
            with os.scandir(directory) as entries:
                for index, entry in enumerate(entries, 1):
                    if index > max_entries:
                        raise ValueError('directory audit limit exceeded')
                    if OBJECT.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                        if entry.name not in objects:
                            candidates += 1
                    else:
                        other_entries += 1
            return {'status': 'PASS_CAS_INTEGRITY_ONLY' if retained_count else 'NO_RETAINED_EVIDENCE',
                    'retained_receipts': retained_count, 'unretained_receipts': unretained_count,
                    'verified_objects': len(objects), 'verified_bytes': total_bytes,
                    'unreferenced_candidates': candidates, 'other_entries': other_entries}
    finally:
        os.close(directory)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--cas-dir', type=Path, required=True)
    parser.add_argument('--max-receipts', type=int, default=MAX_RECEIPTS)
    parser.add_argument('--max-bytes', type=int, default=MAX_BYTES)
    parser.add_argument('--max-entries', type=int, default=MAX_ENTRIES)
    args = parser.parse_args()
    try:
        result = audit(args.db, _read(args.policy), args.cas_dir, max_receipts=args.max_receipts,
                       max_bytes=args.max_bytes, max_entries=args.max_entries)
        print(json.dumps(result, sort_keys=True))
        return 0 if result['status'] == 'PASS_CAS_INTEGRITY_ONLY' else 1
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        print(f'fleet_evidence_cas_audit: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
