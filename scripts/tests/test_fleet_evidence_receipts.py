import concurrent.futures
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_evidence_receipts as gate


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'receipts.db'
        self.key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.policy = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                       'keys': {'verifier-a': self.key.public_key().public_bytes_raw().hex()}}
        self.payload = {'schema': 1, 'tenant': 'tenant-a', 'fleet': 'fleet-111',
                        'signer': 'verifier-a', 'receipt_id': '01' * 16,
                        'component': 'OCAF-AGENT-001', 'source_commit': 'a' * 40,
                        'artifact_digest': 'sha256:' + 'b' * 64,
                        'build_log_digest': 'sha256:' + 'c' * 64,
                        'test_log_digest': 'sha256:' + 'd' * 64,
                        'build_result': 'PASS', 'test_result': 'PASS',
                        'issued_at': 1000, 'expires_at': 1100}

    def envelope(self, payload=None, key=None):
        p = dict(self.payload if payload is None else payload)
        raw = b'OCAF-FLEET-RECEIPT-V1\0' + json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')
        return {'payload': p, 'signature': (key or self.key).sign(raw).hex()}

    def admit(self, receipt=None, policy=None, now=1050):
        return gate.admit(self.db, self.policy if policy is None else policy,
                          self.envelope() if receipt is None else receipt,
                          component='OCAF-AGENT-001', source_commit='a' * 40, now=now)

    def test_missing_database_fails_closed(self):
        with self.assertRaises((OSError, ValueError)):
            self.admit()
        self.assertFalse(self.db.exists())

    def test_signed_receipt_and_durable_replay(self):
        gate.initialize(self.db, self.policy)
        result = self.admit()
        self.assertEqual(result['status'], 'PASS_SIGNED_RECEIPT_ONLY')
        self.assertEqual(result['receipt_id'], self.payload['receipt_id'])
        with self.assertRaises(ValueError):
            self.admit()
        with self.assertRaises(FileExistsError):
            gate.initialize(self.db, self.policy)

    def test_tampered_or_untrusted_signature_does_not_consume(self):
        gate.initialize(self.db, self.policy)
        altered = self.envelope()
        altered['payload']['artifact_digest'] = 'sha256:' + 'e' * 64
        for candidate in (altered, self.envelope(key=Ed25519PrivateKey.from_private_bytes(b'x' * 32))):
            with self.assertRaises(ValueError):
                self.admit(candidate)
        self.admit()

    def test_wrong_binding_or_invalid_result_rejected(self):
        gate.initialize(self.db, self.policy)
        for field, value in [('tenant', 'tenant-b'), ('fleet', 'other'), ('component', 'OCAF-SWARM-01'),
                             ('source_commit', 'b' * 40), ('test_result', 'FAIL'), ('signer', 'unknown'),
                             ('issued_at', True), ('artifact_digest', 'sha256:bad'), ('schema', True)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.admit(self.envelope(dict(self.payload, **{field: value})))
        self.admit()

    def test_expired_future_and_overlong_interval(self):
        gate.initialize(self.db, self.policy)
        for now in (999, 1100):
            with self.assertRaises(ValueError):
                self.admit(now=now)
        with self.assertRaises(ValueError):
            self.admit(self.envelope(dict(self.payload, expires_at=100000)))
        self.admit()

    def test_policy_change_and_duplicate_keys_fail_closed(self):
        gate.initialize(self.db, self.policy)
        changed = copy.deepcopy(self.policy)
        changed['keys']['verifier-b'] = Ed25519PrivateKey.from_private_bytes(b'y' * 32).public_key().public_bytes_raw().hex()
        with self.assertRaises(ValueError):
            self.admit(policy=changed)
        changed['keys']['verifier-b'] = changed['keys']['verifier-a']
        with self.assertRaises(ValueError):
            self.admit(policy=changed)
        self.admit()

    def test_concurrent_replay_only_one_admitted(self):
        gate.initialize(self.db, self.policy)
        def attempt(_):
            try:
                self.admit()
                return True
            except ValueError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            self.assertEqual(sum(executor.map(attempt, range(4))), 1)

    def test_conflicting_signed_nonce_and_swarm_receipt(self):
        gate.initialize(self.db, self.policy)
        self.admit()
        with self.assertRaises(ValueError):
            self.admit(self.envelope(dict(self.payload, artifact_digest='sha256:' + 'f' * 64)))
        payload = dict(self.payload, component='OCAF-SWARM-33', receipt_id='02' * 16)
        result = gate.admit(self.db, self.policy, self.envelope(payload), component='OCAF-SWARM-33', source_commit='a' * 40, now=1050)
        self.assertEqual(result['component'], 'OCAF-SWARM-33')

    def test_strict_json(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'[]', b'{"a":1e999}'):
            with self.assertRaises(ValueError):
                gate.decode_document(raw)


if __name__ == '__main__':
    unittest.main()
