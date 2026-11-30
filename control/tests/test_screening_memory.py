"""Tests for the sandboxed screening MCP server and automatic receipt ingestion into Scientific Memory."""
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from rsi import compose, memory_ingest, memory_snapshot, memory_store
from rsi.paths import Layout
from rsi.records import Records
from rsi.settings import Settings
from rsi.tasks import load_task

RSI_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ScreeningMemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.layout = Layout(self.root)
        for d in (self.layout.records, self.layout.memory, self.layout.work, self.layout.trial,
                  self.layout.sealed, self.layout.tasks, self.layout.owner, self.layout.env,
                  self.layout.library, self.layout.lab_home, self.layout.meta_home):
            d.mkdir(parents=True, exist_ok=True)
        self.pool_sha = 'a' * 64
        self.oracle_dir = self.layout.sealed / 'screening' / 'r04-camp1-dev'
        self.oracle_dir.mkdir(parents=True, exist_ok=True)
        self.oracle_path = self.oracle_dir / 'oracle.json'
        self.oracle_data = {
            'schema': 'rsi-screening-oracle-v1',
            'task_id': 'r04-camp1-dev',
            'target': 'BACE1-4DJX-A',
            'oracle': 'boltz-2.2.1-r04-frozen',
            'query_budget': 2,
            'pool_size': 3,
            'pool_sha256': self.pool_sha,
            'receipts': {
                'B001': {
                    'blind_id': 'B001', 'smiles': 'CCO',
                    'affinity_pred_value': -1.5, 'affinity_probability_binary': 0.92,
                    'q': 7.5, 'status': 'ok', 'hit': True,
                },
                'B002': {
                    'blind_id': 'B002', 'smiles': 'CCN',
                    'affinity_pred_value': 1.2, 'affinity_probability_binary': 0.25,
                    'q': 4.8, 'status': 'structure_warning', 'hit': False,
                },
                'B003': {
                    'blind_id': 'B003', 'smiles': 'CCC',
                    'affinity_pred_value': 0.5, 'affinity_probability_binary': 0.60,
                    'q': 5.5, 'status': 'ok', 'hit': False,
                },
            },
        }
        self.oracle_path.write_text(json.dumps(self.oracle_data), encoding='utf-8')
        server_path = RSI_ROOT / 'work' / 'tools' / 'screening' / 'server.py'
        if not server_path.is_file():
            server_path = RSI_ROOT / 'experiments' / 'bace1' / 'screening_server.py'
        self.server_mod = _load_module('rsi_screening_server', server_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_screening_server_budget_dedup_and_truncation(self):
        state_file = self.layout.work / '.tmp' / 'screening-state' / 'state.json'
        old_env = {k: os.environ.get(k) for k in ('RSI_SCREENING_ORACLE', 'RSI_SCREENING_STATE')}
        os.environ['RSI_SCREENING_ORACLE'] = str(self.oracle_path)
        os.environ['RSI_SCREENING_STATE'] = str(state_file)
        try:
            st = self.server_mod.call_tool('screening_status', {})
            self.assertEqual(st['data']['budget'], 2)
            self.assertEqual(st['data']['remaining_queries'], 2)

            # Query 1 molecule
            r1 = self.server_mod.call_tool('query_oracle', {'blind_ids': ['B001']})
            self.assertEqual(r1['data']['used_queries'], 1)
            self.assertEqual(r1['data']['discovered_hits'], 1)
            self.assertFalse(r1['data']['truncated_by_budget'])
            self.assertEqual(r1['data']['receipts'][0]['query_index'], 1)
            self.assertFalse(r1['data']['receipts'][0]['cached'])

            # Query duplicate B001 + new B002 + over-budget B003
            r2 = self.server_mod.call_tool('query_oracle', {'blind_ids': ['B001', 'B002', 'B003']})
            self.assertEqual(r2['data']['used_queries'], 2)
            self.assertEqual(r2['data']['remaining_queries'], 0)
            self.assertTrue(r2['data']['truncated_by_budget'])
            self.assertEqual([x['blind_id'] for x in r2['data']['receipts']], ['B001', 'B002'])
            self.assertTrue(r2['data']['receipts'][0]['cached'])
            self.assertEqual(r2['data']['receipts'][0]['query_index'], 1)
            self.assertFalse(r2['data']['receipts'][1]['cached'])
            self.assertEqual(r2['data']['receipts'][1]['query_index'], 2)

            # Unknown ID rejected without mutating state
            with self.assertRaises(ValueError):
                self.server_mod.call_tool('query_oracle', {'blind_ids': ['B999']})
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_compose_isolates_oracle_to_screening_server_only(self):
        envelope = {'approval_policy': 'never', 'features': {}, 'apps': {}, 'plugins': {},
                    'rsi': {'windows_offline': True}}
        settings = Settings(
            tool_servers={'screening': {'command': 'python3', 'args': ['-B', 'tools/screening/server.py'], 'network': False}},
        )
        cfg = compose.lab_config(self.layout, envelope, settings, trial=False, codex='codex.exe',
                                 task_id='r04-camp1-dev')
        # Lab's own filesystem rules must NOT expose sealed/screening
        lab_fs = cfg['permissions']['lab']['filesystem']
        self.assertNotIn(str(self.oracle_dir), lab_fs)
        # Screening MCP server wrapper must have read access to oracle_dir and env vars
        scr = cfg['mcp_servers']['screening']
        args_joined = ' '.join(scr['args'])
        self.assertIn('r04-camp1-dev', args_joined)
        if os.name == 'nt':
            self.assertEqual(scr['env']['RSI_SCREENING_ORACLE'], str(self.oracle_path))
        else:
            self.assertIn('RSI_SCREENING_ORACLE=' + str(self.oracle_path), args_joined)

        # Networked screening server must be refused
        bad = Settings(tool_servers={'screening': {'command': 'python3', 'args': ['-B', 'tools/screening/server.py'], 'network': True}})
        problems = compose.tool_server_problems(envelope, bad)
        self.assertTrue(any('screening' in p for p in problems))

    def test_screening_receipts_auto_ingest_and_cross_campaign_recall(self):
        # Produce real tool outputs from screening server
        state_file = self.layout.work / '.tmp' / 'screening-state' / 'state.json'
        old_env = {k: os.environ.get(k) for k in ('RSI_SCREENING_ORACLE', 'RSI_SCREENING_STATE')}
        os.environ['RSI_SCREENING_ORACLE'] = str(self.oracle_path)
        os.environ['RSI_SCREENING_STATE'] = str(state_file)
        try:
            resp = self.server_mod.call_tool('query_oracle', {'blind_ids': ['B001', 'B002']})
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # Build a sealed run record with a native McpToolCall event for server='screening'
        run_id = 'R0001'
        thread_id = 'thread-camp1'
        run_dir = self.layout.records / 'runs' / run_id
        sess_dir = run_dir / 'sessions'
        sess_dir.mkdir(parents=True, exist_ok=True)
        event = {
            'timestamp': '2026-11-30T07:00:00Z',
            'type': 'event_msg',
            'payload': {
                'type': 'item_completed',
                'thread_id': thread_id,
                'item': {
                    'id': 'call_1',
                    'type': 'McpToolCall',
                    'server': 'screening',
                    'tool': 'query_oracle',
                    'arguments': {'blind_ids': ['B001', 'B002']},
                    'status': 'completed',
                    'result': {'content': [{'type': 'text', 'text': json.dumps(resp)}], 'isError': False},
                },
            },
        }
        sess_bytes = (json.dumps(event) + '\n').encode('utf-8')
        sess_file = sess_dir / f'{thread_id}.jsonl'
        sess_file.write_bytes(sess_bytes)
        sess_sha = hashlib.sha256(sess_bytes).hexdigest()

        recs = Records(self.layout.records)
        recs.start_call(run_id, {
            'role': 'lab',
            'purpose': 'task',
            'task': 'r04-camp1-dev',
            'version_before': 'V0001',
            'memory': {'condition': 'live'},
            'started': '2026-11-30T07:00:00Z',
        })
        recs.finish_call(run_id, {
            'status': 'finished',
            'thread_id': thread_id,
            'subagent_threads': [],
            'version_after': 'V0001',
            'memory_collection': {'sessions': 'complete', 'proposals': 'not_requested', 'results': 'complete'},
            'files': {f'sessions/{thread_id}.jsonl': sess_sha},
            'links': {},
            'command': [],
            'ended': '2026-11-30T07:01:00Z',
        })

        # 1. Auto-ingest screening receipts
        reports = memory_ingest.backfill(self.layout)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]['objects'].get('screening_receipt'), 2)
        self.assertEqual(reports[0]['deliveries'].get('screening_receipt'), 2)
        self.assertEqual(reports[0]['rejected'], [])

        # 2. Verify ledger integrity and status counts
        v = memory_ingest.verify(self.layout)
        self.assertEqual(v['objects'], 2)
        st = memory_ingest.status(self.layout)
        self.assertEqual(st['counts']['screening_receipt'], 2)

        # 3. Trial snapshot for SAME task excludes same-task receipts (anti-leakage)
        trial_stage = self.root / 'stage-trial'
        trial_stage.mkdir()
        trial_meta = memory_snapshot.place_snapshot(self.layout, trial_stage, condition='trial', task='r04-camp1-dev')
        self.assertEqual(trial_meta['counts'].get('screening_receipt', 0), 0)
        self.assertEqual(trial_meta['excluded'].get('screening_receipt', 0), 2)

        # 4. Live snapshot for NEXT campaign (r04-camp2-val) includes both receipts and is searchable via memory query
        next_stage = self.root / 'stage-next'
        next_stage.mkdir()
        live_meta = memory_snapshot.place_snapshot(self.layout, next_stage, condition='live')
        self.assertEqual(live_meta['counts'].get('screening_receipt'), 2)

        sys.path.insert(0, str(RSI_ROOT / 'work' / 'tools' / 'memory'))
        try:
            import query as mem_query
            snap = mem_query.Snapshot(next_stage / 'memory')
            hits = list(snap.recall_objects('BACE1 hit yes', kind='evidence'))
            self.assertTrue(any(item['object']['content']['blind_id'] == 'B001' for item in hits))
            warns = list(snap.recall_objects('structure_warning', kind='evidence'))
            self.assertTrue(any(item['object']['content']['blind_id'] == 'B002' for item in warns))
        finally:
            sys.path.pop(0)

    def test_generated_r04_campaigns_load_as_valid_tasks(self):
        for camp in ('r04-camp1-dev', 'r04-camp2-val', 'r04-camp3-test'):
            task = load_task(RSI_ROOT / 'tasks', camp)
            self.assertEqual(task.id, camp)
            self.assertIsNotNone(task.inputs)
            self.assertIsNotNone(task.check)
            self.assertTrue((RSI_ROOT / 'sealed' / 'screening' / camp / 'oracle.json').is_file())


if __name__ == '__main__':
    unittest.main()
