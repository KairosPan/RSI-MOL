"""Owner controller logic only. The live MXC acceptance entry point is runner.py check."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import runner


class ArmTests(unittest.TestCase):
    def test_static_restarts_and_rsi_versions_strategy(self):
        for arm in ('static', 'rsi'):
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temporary:
                pair = Path(temporary)
                for name in ('rsi', 'static'):
                    (pair / name).mkdir()
                calls = []
                receipt = dict(blind_id='example', affinity_pred_value=-1.0, affinity_probability_binary=.7,
                               status='正常')

                def turn(which, role, seed, path, evidence, opposite, strategy, data, args, rejected, baseline_version):
                    self.assertIsNone(baseline_version)
                    self.assertEqual(which, arm)
                    self.assertTrue(opposite.is_dir())
                    self.assertFalse((path / 'work/transient').exists())
                    (path / 'work/transient').write_text('one call only')
                    history = json.loads((path / 'public/receipts.json').read_bytes())
                    calls.append(role)
                    if arm == 'static':
                        self.assertIsNone(strategy)
                    else:
                        file = strategy / 'notes'
                        self.assertEqual(file.read_text() if file.exists() else '', ','.join(calls[:-1]))
                        file.write_text(','.join(calls))
                    if role == 'meta':
                        return 'updated'
                    if not history:
                        return '{"action":"query","ids":["example"]}'
                    self.assertEqual(history, [receipt])
                    if not rejected:
                        return '{"action":"query","ids":["unknown"]}'
                    return '{"action":"stop","report":"finished"}'

                with patch.object(runner, 'round_call', side_effect=turn), \
                        patch.object(runner.oracle, 'submit', side_effect=([receipt], runner.oracle.OutOfPool())), \
                        patch.object(runner.oracle, 'finish') as finish:
                    runner.run_arm(arm, pair, pair / 'unused', 'seed', {'task.md': b'test'}, None)
                self.assertEqual(calls, ['lab'] * 3 if arm == 'static' else ['lab','meta','lab','meta','lab'])
                finish.assert_called_once_with(pair / 'unused', arm, 'voluntary-stop')

    def test_both_arms_start_from_v0001_but_only_rsi_keeps_edits(self):
        seed = {'AGENTS.md': b'initial instructions', 'notes/README.md': b'baseline note'}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static = root / 'static'
            self.assertIsNone(runner.prepare({}, static, [], None, 'static', seed))
            first = runner.prepare({}, root / 'rsi', [], None, 'rsi', seed)
            for name, content in seed.items():
                self.assertEqual((static / 'work' / name).read_bytes(), content)
                self.assertEqual((first / name).read_bytes(), content)
            (static / 'work/notes/README.md').write_bytes(b'static scratch')
            (first / 'notes/README.md').write_bytes(b'evolved')
            second_static = root / 'static-again'
            runner.prepare({}, second_static, [], None, 'static', seed)
            second = runner.prepare({}, root / 'rsi-again', [], first, 'rsi', seed)
            self.assertEqual((second_static / 'work/notes/README.md').read_bytes(), b'baseline note')
            self.assertEqual((second / 'notes/README.md').read_bytes(), b'evolved')

    def test_missing_output_interrupts_without_submitting(self):
        with tempfile.TemporaryDirectory() as temporary:
            pair = Path(temporary)
            for arm in ('rsi','static'):
                (pair / arm).mkdir()
            with patch.object(runner, 'round_call', return_value=''), \
                    patch.object(runner.oracle, 'submit') as submit, patch.object(runner.oracle, 'finish') as finish:
                with self.assertRaises(ValueError):
                    runner.run_arm('static', pair, pair / 'unused', 'seed', {}, None)
            submit.assert_not_called()
            finish.assert_called_once_with(pair / 'unused', 'static', 'interrupted')
