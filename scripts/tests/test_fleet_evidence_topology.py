"""Fleet topology and collector admission regressions."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('fleet_topology', ROOT / 'scripts/evidence_pipeline.py')
assert SPEC and SPEC.loader
pipeline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pipeline)


def record():
    agents, swarms = [], []
    index = 1
    for group in range(1, 34):
        members = []
        for _ in range(4 if group <= 12 else 3):
            agent_id = f'OCAF-AGENT-{index:03d}'
            agents.append({'agent_id': agent_id, 'swarm_id': f'G{group:02d}',
                           'evidence_status': 'PENDING_EVIDENCE'})
            members.append(agent_id)
            index += 1
        swarms.append({'swarm_id': f'OCAF-SWARM-{group:02d}', 'members': members,
                       'evidence_status': 'PENDING_EVIDENCE'})
    return {'schema_version': 1, 'status': 'PENDING_EVIDENCE',
            'counts': {'agents': 111, 'swarms': 33}, 'agents': agents, 'swarms': swarms}


class TopologyTests(unittest.TestCase):
    def test_valid_topology_accepts_reordering(self):
        data = record()
        data['agents'].reverse()
        data['swarms'].reverse()
        for swarm in data['swarms']:
            swarm['members'].reverse()
        self.assertEqual(pipeline.validate(data), [])

    def test_agent_wrong_or_missing_group_rejected(self):
        for group in ('G02', None, [], 'OCAF-SWARM-01'):
            with self.subTest(group=group):
                data = record()
                data['agents'][0]['swarm_id'] = group
                self.assertTrue(pipeline.validate(data))

    def test_swarm_invalid_membership_rejected(self):
        for members in (None, [], 'OCAF-AGENT-001', ['OCAF-AGENT-001'] * 4,
                        ['OCAF-AGENT-001', 'OCAF-AGENT-002', 'OCAF-AGENT-003', {}],
                        ['OCAF-AGENT-001', 'OCAF-AGENT-002', 'OCAF-AGENT-003', 'OCAF-AGENT-005']):
            with self.subTest(members=members):
                data = record()
                data['swarms'][0]['members'] = members
                self.assertTrue(pipeline.validate(data))

    def test_consistent_but_noncanonical_swap_rejected(self):
        data = record()
        data['agents'][0]['swarm_id'], data['agents'][4]['swarm_id'] = 'G02', 'G01'
        data['swarms'][0]['members'][0], data['swarms'][1]['members'][0] = (
            data['swarms'][1]['members'][0], data['swarms'][0]['members'][0])
        self.assertTrue(pipeline.validate(data))

    def test_collector_rejects_invalid_topology_before_overwriting(self):
        for invalid in (False, True):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                data = record()
                agents = {'agents': [dict(agent, group_id=agent['swarm_id']) for agent in data['agents']]}
                swarms = {'swarms': data['swarms']}
                if invalid:
                    swarms['swarms'][0]['members'].pop()
                a, s, out = root / 'agents.json', root / 'swarms.json', root / 'evidence.json'
                a.write_text(json.dumps(agents))
                s.write_text(json.dumps(swarms))
                out.write_bytes(b'previous evidence')
                with patch.multiple(pipeline, AGENTS=a, SWARMS=s), patch.object(
                        pipeline, 'git_commit', return_value=('a' * 40, None)):
                    if invalid:
                        with self.assertRaises(ValueError):
                            pipeline.collect(out)
                        self.assertEqual(out.read_bytes(), b'previous evidence')
                    else:
                        result = pipeline.collect(out)
                        self.assertEqual(pipeline.validate(result), [])
                        self.assertEqual(json.loads(out.read_bytes()), result)
                        self.assertEqual(result['status'], 'PENDING_EVIDENCE')


if __name__ == '__main__':
    unittest.main()
