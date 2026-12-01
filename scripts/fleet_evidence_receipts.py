#!/usr/bin/env python3
"""Local Ed25519 fleet receipt and optional byte admission; not execution proof."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
from typing import Callable

from fleet_evidence_storage import archive_artifact, verify_artifact
from fleet_evidence_checkpoint import verify_checkpoint_transaction

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b'OCAF-FLEET-RECEIPT-V1\0'
MAX_BYTES = 65536
MAX_TTL = 86400
MAX_LOG_BYTES = 64 * 1024 * 1024
FIELDS = set('schema tenant fleet signer receipt_id component source_commit artifact_digest build_log_digest test_log_digest build_result test_result issued_at expires_at'.split())


def _match(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _id(value):
    return _match(value, r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject(_):
    raise ValueError('non-integer JSON number')


def decode_document(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError('invalid document size')
    result = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_reject, parse_float=_reject)
    if not isinstance(result, dict):
        raise ValueError('expected JSON object')
    return result


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('expected regular document')
        return decode_document(stream.read(MAX_BYTES + 1))


def _policy(policy):
    if (not isinstance(policy, dict) or set(policy) != {'schema', 'tenant', 'fleet', 'keys'}
            or type(policy['schema']) is not int or policy['schema'] != 1
            or not _id(policy['tenant']) or not _id(policy['fleet'])):
        raise ValueError('invalid trust policy')
    keys = policy['keys']
    if (not isinstance(keys, dict) or not 1 <= len(keys) <= 256
            or any(not _id(k) or not _match(v, r'[0-9a-f]{64}') for k, v in keys.items())
            or len(set(keys.values())) != len(keys)):
        raise ValueError('invalid or duplicate signer keys')
    return hashlib.sha256(b'OCAF-FLEET-TRUST-V1\0' + _canonical(policy)).hexdigest()


def _component(value):
    return (_match(value, r'OCAF-AGENT-[0-9]{3}') and 1 <= int(value[-3:]) <= 111
            or _match(value, r'OCAF-SWARM-[0-9]{2}') and 1 <= int(value[-2:]) <= 33)


def _connect(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('receipt database must be a regular file')
    db = sqlite3.connect(path.absolute().as_uri() + '?mode=rw', uri=True, timeout=5)
    try:
        db.execute('PRAGMA synchronous=FULL')
    except BaseException:
        db.close()
        raise
    return db


def initialize(path: Path, policy: dict) -> None:
    """Explicit operator bootstrap; never recreate or reset an existing ledger."""
    fingerprint = _policy(policy)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(_connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE trust (id INTEGER PRIMARY KEY CHECK(id=1), fingerprint TEXT NOT NULL)')
        db.execute('INSERT INTO trust VALUES (1, ?)', (fingerprint,))
        db.execute('CREATE TABLE receipts (id TEXT PRIMARY KEY NOT NULL, envelope BLOB NOT NULL, admitted_at INTEGER NOT NULL)')
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _verify(policy: dict, envelope: dict, *, component: str, source_commit: str, now: int) -> tuple[str, bytes]:
    fingerprint = _policy(policy)
    if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
        raise ValueError('invalid receipt envelope')
    p = envelope['payload']
    signature = envelope['signature']
    if (not isinstance(p, dict) or set(p) != FIELDS or type(p['schema']) is not int or p['schema'] != 1
            or p['tenant'] != policy['tenant'] or p['fleet'] != policy['fleet']
            or not _id(p['signer']) or p['signer'] not in policy['keys']
            or not _component(component) or p['component'] != component
            or not _match(source_commit, r'[0-9a-f]{40}') or p['source_commit'] != source_commit
            or not _match(p['receipt_id'], r'[0-9a-f]{32}') or not _match(signature, r'[0-9a-f]{128}')
            or any(not _match(p[k], r'sha256:[0-9a-f]{64}') for k in ('artifact_digest', 'build_log_digest', 'test_log_digest'))
            or p['build_result'] != 'PASS' or p['test_result'] != 'PASS'):
        raise ValueError('receipt identity, binding or evidence rejected')
    issued, expires = p['issued_at'], p['expires_at']
    if (any(type(v) is not int for v in (issued, expires, now))
            or not 0 <= issued <= now < expires <= 2**63 - 1 or expires - issued > MAX_TTL):
        raise ValueError('receipt time window rejected')
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(policy['keys'][p['signer']])).verify(bytes.fromhex(signature), DOMAIN + _canonical(p))
    except (InvalidSignature, ValueError) as exc:
        raise ValueError('receipt signature rejected') from exc
    return fingerprint, _canonical(envelope)


def _persist(path: Path, fingerprint: str, raw: bytes, now: int,
             sizes: tuple[int, int, int] | None = None, *,
             clock: Callable[[], int] | None = None,
             cas_dir: Path | None = None,
             anchor: tuple[Path, str] | None = None) -> dict:
    p = decode_document(raw)['payload']
    try:
        with closing(_connect(path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT id, fingerprint FROM trust').fetchall() != [(1, fingerprint)]:
                raise ValueError('receipt ledger trust policy mismatch')
            if anchor is not None:
                verify_checkpoint_transaction(db, *anchor, fingerprint)
            if clock is not None:
                current = clock()
                if type(current) is not int or not now <= current < p['expires_at']:
                    raise ValueError('receipt time window rejected after writer lock')
                now = current
            db.execute('INSERT INTO receipts VALUES (?, ?, ?)', (p['receipt_id'], raw, now))
            if sizes is not None:
                db.execute('CREATE TABLE IF NOT EXISTS verified_files ('
                           'id TEXT PRIMARY KEY NOT NULL REFERENCES receipts(id), '
                           'artifact_bytes INTEGER NOT NULL CHECK(artifact_bytes >= 0), '
                           'build_log_bytes INTEGER NOT NULL CHECK(build_log_bytes >= 0), '
                           'test_log_bytes INTEGER NOT NULL CHECK(test_log_bytes >= 0))')
                db.execute('INSERT INTO verified_files (id, artifact_bytes, build_log_bytes, test_log_bytes) VALUES (?, ?, ?, ?)',
                           (p['receipt_id'], *sizes))
            if cas_dir is not None:
                db.execute('CREATE TABLE IF NOT EXISTS retained_files ('
                           'id TEXT PRIMARY KEY NOT NULL REFERENCES verified_files(id), '
                           'store_path TEXT NOT NULL)')
                db.execute('INSERT INTO retained_files VALUES (?, ?)',
                           (p['receipt_id'], str(cas_dir.absolute())))
            if anchor is not None:
                verify_checkpoint_transaction(db, *anchor, fingerprint)
    except sqlite3.IntegrityError as exc:
        raise ValueError('receipt replay or ledger constraint rejected') from exc
    except sqlite3.Error as exc:
        raise ValueError('receipt ledger unavailable') from exc
    return {'status': ('PASS_SIGNED_RECEIPT_AND_CAS_ONLY' if cas_dir is not None else
                       'PASS_SIGNED_RECEIPT_ONLY' if sizes is None else 'PASS_SIGNED_RECEIPT_AND_BYTES_ONLY'),
            'component': p['component'], 'receipt_id': p['receipt_id'],
            'receipt_sha256': hashlib.sha256(raw).hexdigest(),
            **({'checkpoint_status': 'PASS_CHECKPOINT_EXTENSION_ONLY'} if anchor is not None else {})}


def admit(path: Path, policy: dict, envelope: dict, *, component: str, source_commit: str, now: int,
          clock: Callable[[], int] | None = None,
          anchor: tuple[Path, str] | None = None) -> dict:
    """Use a live clock for admission; explicit fixed now remains a legacy lab API."""
    fingerprint, raw = _verify(policy, envelope, component=component, source_commit=source_commit, now=now)
    return _persist(path, fingerprint, raw, now, clock=clock, anchor=anchor)


def admit_files(path: Path, policy: dict, envelope: dict, *, component: str, source_commit: str,
                artifact: Path, build_log: Path, test_log: Path,
                clock: Callable[[], int] = lambda: int(time.time()),
                cas_dir: Path | None = None,
                anchor: tuple[Path, str] | None = None) -> dict:
    """Verify signed claims, then actual bytes, then atomically admit both records."""
    started = clock()
    fingerprint, raw = _verify(policy, envelope, component=component, source_commit=source_commit, now=started)
    p = decode_document(raw)['payload']
    if cas_dir is None:
        sizes = (verify_artifact(artifact, p['artifact_digest']),
                 verify_artifact(build_log, p['build_log_digest'], max_bytes=MAX_LOG_BYTES),
                 verify_artifact(test_log, p['test_log_digest'], max_bytes=MAX_LOG_BYTES))
    else:
        sizes = (archive_artifact(artifact, cas_dir, p['artifact_digest']),
                 archive_artifact(build_log, cas_dir, p['build_log_digest'], max_bytes=MAX_LOG_BYTES),
                 archive_artifact(test_log, cas_dir, p['test_log_digest'], max_bytes=MAX_LOG_BYTES))
    now = clock()
    if type(now) is not int or not started <= now < p['expires_at']:
        raise ValueError('receipt time window rejected after byte verification')
    return _persist(path, fingerprint, raw, now, sizes, clock=clock, cas_dir=cas_dir, anchor=anchor)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('init', 'admit', 'admit-files'))
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--receipt', type=Path)
    parser.add_argument('--component')
    parser.add_argument('--source-commit')
    parser.add_argument('--artifact', type=Path)
    parser.add_argument('--build-log', type=Path)
    parser.add_argument('--test-log', type=Path)
    parser.add_argument('--cas-dir', type=Path)
    parser.add_argument('--checkpoint', type=Path)
    parser.add_argument('--checkpoint-sha256')
    args = parser.parse_args()
    files = (args.artifact, args.build_log, args.test_log)
    try:
        if (args.checkpoint is None) != (args.checkpoint_sha256 is None):
            raise ValueError('checkpoint and independently trusted digest must be supplied together')
        anchor = (args.checkpoint, args.checkpoint_sha256) if args.checkpoint is not None else None
        if args.command == 'init' and anchor is not None:
            raise ValueError('init does not accept checkpoint arguments')
        policy = _read(args.policy)
        if args.command != 'admit-files' and any(x is not None for x in (*files, args.cas_dir)):
            raise ValueError('file arguments require admit-files')
        if args.command == 'init':
            if any(x is not None for x in (args.receipt, args.component, args.source_commit)):
                raise ValueError('init does not accept receipt arguments')
            initialize(args.db, policy)
            result = {'status': 'LEDGER_INITIALIZED'}
        else:
            if any(x is None for x in (args.receipt, args.component, args.source_commit)):
                raise ValueError('admit requires receipt, component and source commit')
            envelope = _read(args.receipt)
            if args.command == 'admit-files':
                if any(x is None for x in files):
                    raise ValueError('admit-files requires artifact and both logs')
                result = admit_files(args.db, policy, envelope, component=args.component,
                                     source_commit=args.source_commit, artifact=args.artifact,
                                     build_log=args.build_log, test_log=args.test_log, cas_dir=args.cas_dir,
                                     anchor=anchor)
            else:
                result = admit(args.db, policy, envelope, component=args.component,
                               source_commit=args.source_commit, now=int(time.time()),
                               clock=lambda: int(time.time()), anchor=anchor)
        print(json.dumps(result))
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        print(f'fleet_evidence_receipts: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
