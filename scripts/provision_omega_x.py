#!/usr/bin/env python3
"""Offline, pinned source provisioning; not a sandbox or runtime attestation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import venv

REPOSITORY = 'mojealterego/Omega-X-Evolution-'
REVISION = 'e33df08418ff3ccdd71c85c0c71a57d04dfb4202'
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MANIFEST = Path(__file__).with_name('omega_x_source_lock.json')


class ProvisionError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def read_pinned(root_fd, item):
    parts = item['path'].split('/')
    directory = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != item['size']:
                raise ProvisionError('unexpected source type or size: ' + item['path'])
            data = handle.read(item['size'] + 1)
    finally:
        os.close(directory)
    blob = hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
    if len(data) != item['size'] or blob != item['blob']:
        raise ProvisionError('source blob mismatch: ' + item['path'])
    return data


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or set(manifest) != {'schema', 'repository', 'revision', 'files'} or type(manifest['schema']) is not int or manifest['schema'] != 1 or manifest['repository'] != REPOSITORY or manifest['revision'] != REVISION:
        raise ProvisionError('wrong source lock identity')
    files = manifest['files']
    if not isinstance(files, list) or not 3 <= len(files) <= 512:
        raise ProvisionError('invalid source lock size')
    seen = set()
    total = 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {'path', 'size', 'blob'}:
            raise ProvisionError('invalid source lock entry')
        path, size, blob = item['path'], item['size'], item['blob']
        if not isinstance(path, str) or not (path == 'LICENSE' or re.fullmatch(r'omega_x_evolution/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py', path)) or path in seen:
            raise ProvisionError('invalid or duplicate source path')
        if type(size) is not int or not 0 <= size <= MAX_FILE or not isinstance(blob, str) or not re.fullmatch(r'[0-9a-f]{40}', blob):
            raise ProvisionError('invalid source size or blob')
        seen.add(path)
        total += size
    if total > MAX_TOTAL or not {'LICENSE', 'omega_x_evolution/__init__.py', 'omega_x_evolution/meta.py'} <= seen:
        raise ProvisionError('incomplete or excessive source lock')
    return files


def provision(source, destination, manifest):
    """The caller must trust Python, the lock, and the destination parent."""
    if os.name != 'posix' or sys.version_info < (3, 10):
        raise ProvisionError('requires POSIX Python 3.10+')
    files = validate_manifest(manifest)
    source, destination = Path(source).absolute(), Path(destination).absolute()
    if os.path.lexists(destination):
        raise ProvisionError('destination already exists')
    try:
        root_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            verified = [(item, read_pinned(root_fd, item)) for item in files]
        finally:
            os.close(root_fd)
    except OSError as exc:
        raise ProvisionError('cannot read pinned source') from exc
    # Verify all bytes before reserving a new, owner-controlled destination.
    # Never delete a preexisting directory, even if another writer races us.
    try:
        destination.mkdir(mode=0o700)
    except OSError as exc:
        raise ProvisionError('cannot reserve destination') from exc
    try:
        venv.EnvBuilder(with_pip=False, symlinks=False).create(destination)
        exe = destination / 'bin/python'
        env = {'PATH': os.defpath}
        purelib = Path(subprocess.check_output([exe, '-I', '-B', '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'], env=env, text=True, timeout=30).strip()).resolve(strict=True)
        if not purelib.is_relative_to(destination.resolve()):
            raise ProvisionError('venv package path outside destination')
        records = []
        for item, data in verified:
            target = destination / 'OMEGA-X-LICENSE' if item['path'] == 'LICENSE' else purelib / item['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as handle:
                handle.write(data)
            records.append({**item, 'sha256': hashlib.sha256(data).hexdigest()})
        receipt = {'schema': 1, 'repository': REPOSITORY, 'revision': REVISION, 'source_lock_sha256': hashlib.sha256(canonical(manifest)).hexdigest(), 'interpreter': str(exe), 'files': records, 'runtime_attestation': 'NOT_PERFORMED', 'release_admission': 'DENY'}
        (destination / 'ocaf-omega-x-provenance.json').write_bytes(canonical(receipt) + b'\n')
        return receipt
    except BaseException:
        shutil.rmtree(destination)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='local pinned upstream checkout')
    parser.add_argument('destination', type=Path, help='new venv in trusted directory')
    args = parser.parse_args()
    try:
        manifest = json.loads(MANIFEST.read_bytes())
        receipt = provision(args.source, args.destination, manifest)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'provisioning refused: {exc}\n')
    print(json.dumps({k: v for k, v in receipt.items() if k != 'files'}, indent=2))


if __name__ == '__main__':
    main()
