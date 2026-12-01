import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/provision_omega_x.py'
SPEC = importlib.util.spec_from_file_location('provision_omega_x', SCRIPT)
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)


def entry(path, data):
    return {'path': path, 'size': len(data), 'blob': hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()}


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'src'
        self.source.mkdir()
        self.files = {'omega_x_evolution/__init__.py': b'', 'omega_x_evolution/meta.py': b'print("isolated-fixture")\n', 'LICENSE': b'test license\n'}
        for path, data in self.files.items():
            target = self.source / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
        self.manifest = {'schema': 1, 'repository': p.REPOSITORY, 'revision': p.REVISION, 'files': [entry(k,v) for k,v in sorted(self.files.items())]}
        self.dest = self.root / 'venv'

    def test_isolated_python_executes_only_pinned_package(self):
        (self.source / 'omega_x_evolution/extra.py').write_text('raise RuntimeError()')
        result = p.provision(self.source, self.dest, self.manifest)
        exe = Path(result['interpreter'])
        proc = subprocess.run([exe, '-I', '-B', '-m', 'omega_x_evolution.meta'], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(proc.stdout.strip(), 'isolated-fixture')
        self.assertEqual(len(result['files']), 3)
        self.assertFalse(any(self.dest.rglob('extra.py')))
        self.assertEqual(json.loads((self.dest/'ocaf-omega-x-provenance.json').read_text()), result)
        self.assertEqual(result['runtime_attestation'], 'NOT_PERFORMED')

    def test_changed_bytes_fail_without_destination(self):
        (self.source/'omega_x_evolution/meta.py').write_bytes(b'x'*len(self.files['omega_x_evolution/meta.py']))
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        self.assertFalse(self.dest.exists())

    def test_symlink_file_and_parent_rejected(self):
        path = self.source/'omega_x_evolution/meta.py'
        path.unlink()
        other = self.root/'outside.py'
        other.write_bytes(self.files['omega_x_evolution/meta.py'])
        path.symlink_to(other)
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        path.unlink()
        path.write_bytes(other.read_bytes())
        parent = path.parent
        parent.rename(self.root/'outside-dir')
        parent.symlink_to(self.root/'outside-dir', target_is_directory=True)
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        self.assertFalse(self.dest.exists())

    def test_missing_file_rejected(self):
        (self.source/'LICENSE').unlink()
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        self.assertFalse(self.dest.exists())

    def test_duplicate_traversal_and_revision_rejected(self):
        for patch in [{'revision':'0'*40}, {'files':self.manifest['files']*2}, {'files':self.manifest['files']+[entry('omega_x_evolution/../escape.py',b'')]}]:
            with self.subTest(patch=patch):
                with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,{**self.manifest,**patch})
                self.assertFalse(self.dest.exists())

    def test_existing_destination_preserved(self):
        self.dest.mkdir()
        sentinel=self.dest/'keep'
        sentinel.write_text('keep')
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        self.assertEqual(sentinel.read_text(),'keep')

    def test_fifo_rejected_without_blocking(self):
        import os
        f=self.source/'omega_x_evolution/meta.py'
        f.unlink()
        os.mkfifo(f)
        with self.assertRaises(p.ProvisionError): p.provision(self.source,self.dest,self.manifest)
        self.assertFalse(self.dest.exists())

if __name__ == '__main__': unittest.main()
