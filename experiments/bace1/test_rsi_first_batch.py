"""Synthetic first-turn tests; neither a real model nor an oracle is available."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import rsi_first_batch as first


class FirstBatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'first'
        self.inputs = {'task.md': b'task', 'candidates.csv': b'blind_id,smiles\nb,C\na,O\n'}
        self.enterContext(patch.object(first, 'ROOT', self.root))
        self.enterContext(patch.dict(first.COMMON, public_sha256=first.sha(self.inputs['candidates.csv'])))
        self.enterContext(patch.object(first.runner, 'TARGETS', {}))
        self.enterContext(patch.object(first.runner, 'TASK_HASH', first.sha(self.inputs['task.md'])))
        self.read_public = self.enterContext(patch.object(first.runner, 'read_public', return_value=self.inputs))
        self.enterContext(patch.object(first.runner, 'load_v0001', return_value=(first.BASELINE, {'AGENTS.md': b'V1'})))
        self.oracle = self.enterContext(patch.object(first.runner.oracle, 'submit', side_effect=AssertionError))
        self.enterContext(patch.object(first.runner.oracle, 'finish', side_effect=AssertionError))
        self.round = self.enterContext(patch.object(first.runner, 'round_call', side_effect=self.native_fixture))
        self.decision = {'action': 'query', 'ids': ['b', 'a', 'b']}
        self.args = SimpleNamespace(endpoint=None, call_seconds=60)
        self.reg = SimpleNamespace(receipt=dict(first.COMMON))

    def native_fixture(self, arm, role, seed, call, evidence, opposite, strategy, inputs, args, rejected, baseline):
        self.assertEqual((arm, role, seed, rejected, baseline), ('rsi', 'lab', first.SEED, False, 'V0001'))
        self.assertEqual((strategy / 'AGENTS.md').read_bytes(), b'V1')
        self.assertEqual(json.loads((call / 'public/receipts.json').read_bytes()), [])
        self.assertEqual((call / 'public/candidates.csv').read_bytes(), self.inputs['candidates.csv'])
        self.assertEqual({p.name for p in (call / 'public').iterdir()}, {*self.inputs, 'receipts.json'})
        self.assertTrue(opposite.is_dir())
        model, effort = first.runner.sandbox.MODELS['lab']
        first.atomic_json(call / 'isolation.json', {'policy': {'windows': {'sandbox': 'mxc'},
                          'permissions': {'blind': {'network': {'enabled': False}}}},
                          'verified': {'owner_verified_writes': True, 'configuration_network_enabled': False,
                                       'loopback_connections_from_sandbox': 0}})
        (strategy / 'notes.md').write_text('persisted', encoding='utf-8')
        rec = call / 'record'
        rec.mkdir()
        for file, content in [('last-message.txt', json.dumps(self.decision)), ('prompt.txt', 'fixture prompt'),
                              ('stderr.txt', ''), ('events.jsonl', json.dumps({'type': 'turn.completed',
                               'usage': {'input_tokens': 7}}) + '\n')]:
            (rec / file).write_text(content, encoding='utf-8')
        first.atomic_json(call / 'usage.json', {'arm': 'rsi', 'role': 'lab', 'usage': {'input_tokens': 7},
                          'model': model, 'effort': effort, 'status': 'finished', 'start_utc': '2026-11-29T13:00:00Z',
                          'wall_seconds': 2, 'cpu_seconds': 0.25})
        return json.dumps(self.decision)

    def read(self, result, registration=None):
        return first.load_checkpoint(Path(result['checkpoint']), result['sha256'], registered=registration or self.reg,
                                     seed=first.SEED, inputs=self.inputs, baseline_info=first.BASELINE)

    def test_order_strategy_cost_and_idempotence(self):
        result = first.bootstrap(self.args)
        self.assertEqual(first.bootstrap(self.args), result)
        self.assertEqual(self.round.call_count, 1)
        decision, strategy, usage = self.read(result)
        self.assertEqual(decision, self.decision)
        self.assertEqual((strategy / 'notes.md').read_text(), 'persisted')
        self.assertEqual(usage['usage'], {'input_tokens': 7})
        for part in ('dgx-b200', 'b200-mig90'):
            self.read(result, SimpleNamespace(receipt={**first.COMMON, 'partition': part}))
        with self.assertRaisesRegex(ValueError, 'pilot_policy'):
            self.read(result, SimpleNamespace(receipt={**first.COMMON, 'pilot_policy': 'skip'}))
        with self.assertRaisesRegex(ValueError, 'pilot_plan_sha256'):
            self.read(result, SimpleNamespace(receipt={**first.COMMON, 'pilot_plan_sha256': '0' * 64}))
        with self.assertRaisesRegex(ValueError, 'formal_sha256'):
            self.read(result, SimpleNamespace(receipt={**first.COMMON, 'formal_sha256': '0' * 64}))
        (strategy / 'notes.md').write_text('changed', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'strategy'):
            self.read(result)
        self.oracle.assert_not_called()

    def test_while_pilot_pending_only_formal_public_inputs_can_reach_lab(self):
        self.assertEqual(first.COMMON['pilot_policy'], 'measure_only')
        self.assertNotIn('direct_formal_plan_sha256', first.COMMON)
        self.inputs['pilot.csv'] = b'private roster must not reach the Lab'
        with self.assertRaisesRegex(ValueError, 'public inputs'):
            first.bootstrap(self.args)
        path = self.read_public.call_args.args[0]
        self.assertEqual(path, first.runner.SEALED / first.RUN_ID / 'pools/candidates.csv')
        self.round.assert_not_called()
        self.oracle.assert_not_called()

    def test_voluntary_stop_is_sealed_and_never_recalled(self):
        self.decision = {'action': 'stop', 'report': 'The search is complete.'}
        result = first.bootstrap(self.args)
        self.assertEqual(result['action'], 'stop')
        (self.root / first.CHECKPOINT).unlink()  # Death between native turn and atomic publication.
        self.assertEqual(self.read(first.bootstrap(self.args))[0], self.decision)
        self.assertEqual(self.round.call_count, 1)

    def test_no_output_failure_can_retry_without_reusing_failed_strategy(self):
        def fail(*args):
            (args[6] / 'notes.md').write_text('aborted before provider replied')
            raise RuntimeError('synthetic transport failure')
        self.round.side_effect = fail
        with self.assertRaisesRegex(RuntimeError, 'transport'):
            first.bootstrap(self.args)
        self.assertTrue((self.root / first.CALL / 'failure.json').is_file())
        self.round.side_effect = self.native_fixture
        result = first.bootstrap(self.args)
        self.assertEqual(self.read(result)[0], self.decision)
        self.assertEqual(self.read(result)[2]['earlier_attempts_without_decision'],
                         [{'path': 'failed-attempts/00001-lab', 'usage': None}])
        self.assertTrue((self.root / 'failed-attempts/00001-lab/failure.json').is_file())
        self.assertEqual(self.round.call_count, 2)

    def test_completed_but_invalid_answer_must_not_trigger_a_second_model_call(self):
        self.decision = {'action': 'stop', 'report': ''}
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'explicit report'):
                first.bootstrap(self.args)
        self.assertEqual(self.round.call_count, 1)

    def test_disconnected_after_decision_event_never_replaces_it(self):
        def interrupted(*args):
            call = args[3]
            (call / 'record').mkdir()
            event = {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(self.decision)}}
            (call / 'record/events.jsonl').write_text(json.dumps(event) + '\n', encoding='utf-8')
            first.atomic_json(call / 'isolation.json', {'policy': {'windows': {'sandbox': 'mxc'},
                              'permissions': {'blind': {'network': {'enabled': False}}}}, 'verified': {
                              'owner_verified_writes': True, 'configuration_network_enabled': False,
                              'loopback_connections_from_sandbox': 0}})
            raise RuntimeError('connection closed')
        self.round.side_effect = interrupted
        with self.assertRaisesRegex(RuntimeError, 'connection closed'):
            first.bootstrap(self.args)
        with self.assertRaisesRegex(ValueError, 'no completed native decision'):
            first.bootstrap(self.args)
        self.assertEqual(self.round.call_count, 1)


if __name__ == '__main__':
    unittest.main()
