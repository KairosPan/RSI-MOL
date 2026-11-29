"""Capture the first native RSI Lab turn before the formal BACE1 oracle is available."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runner
from rsi.codexrun import RECORD_FILES


RUN_ID = '20261129-v0001-stratified-r02'
SEED = 'b200-v0001-stratified-r02-phase1-01'
BASELINE = {'version': 'V0001', 'commit': '57c671568047f7f4483bb78494a9ad79795452ae',
            'tree': 'aa229be8bdafe56e89eb25fa1c18b01693355bc9'}
COMMON = {
    'round': 'r02', 'run_id': RUN_ID, 'initial_arms': ['rsi'], 'pilot_policy': 'measure_only',
    'pool_manifest_sha256': '44d48646203fea0a81baa35d573edf916d924fb897d896eaaf75c8cfbc8bfcb5',
    'pilot_sha256': 'e369364850384bf21613c2bf9adbad81c9e2a5f5b604e346c3805701f95bb49d',
    'formal_sha256': '018de14d3f09c07a128bfaaae80c0f02ffe47389d5568bcf3143a563b58d81d6',
    'public_sha256': '50e55347538a770cfefa3b1c72a0c9a83b1768b6e04f277d9e9f1ff47039cea7',
    'preregistration_sha256': '6a6f7ac7eef7796b38f43ea077cf5c1f7498efc6bfd1fd65def8ade281a2357e',
    'arm_plan_sha256': '0d55bead506c6132bfcea60b6fe6bb53ea9795f972d061a0f2261b0bc2c01bcc',
    'pilot_plan_sha256': '3e67d744a0e8be8c3659cbbd7b978497442ca9ddc7df7249911c1c08ead82f26',
}
ROOT = runner.SEALED / RUN_ID / 'rsi-first-batch'
CALL = 'rsi/00001-lab'
CHECKPOINT = 'first-batch.json'
sha = runner.oracle.sha
require = runner.oracle.require


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write((runner.oracle.encode(value) + '\n').encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def writer_lock(root):
    # Native locks drop on process exit, including a crashed controller. The file
    # stays in place so overlapping launches can never acquire different lock files.
    import msvcrt
    file = runner.physical(root / 'controller.lock')
    with file.open('a+b') as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise runner.Refused('Another process owns the first Lab call') from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def file_hash(path):
    return runner.sandbox.sha(runner.regular(path))


def tree_hashes(directory):
    hashes = {}
    for path in sorted(runner.physical(directory).iterdir()):
        runner.physical(path)
        if path.is_dir():
            hashes[path.name + '/'] = tree_hashes(path)
        else:
            hashes[path.name] = file_hash(path)
    return hashes


def validated_decision(text):
    decision = runner.oracle.document(text)
    require(isinstance(decision, dict), 'Lab final message requires a JSON object')
    if decision.get('action') == 'stop':
        require(set(decision) == {'action', 'report'} and isinstance(decision['report'], str)
                and decision['report'].strip(), 'A voluntary stop requires an explicit report')
    else:
        require(set(decision) == {'action', 'ids'} and decision['action'] == 'query',
                'Lab final message is not an ordered query or an explicit stop')
        runner.oracle.request_fields({'batch_id': 'batch-1', 'ids': decision['ids']})
    return decision


def identity(seed, inputs, baseline_info):
    require(seed == SEED and baseline_info == BASELINE, 'First Lab seed or V0001 identity differs')
    hashes = {k: sha(v) for k, v in inputs.items()}
    expected = {'task.md': runner.TASK_HASH, 'candidates.csv': COMMON['public_sha256'], **runner.TARGETS}
    require(hashes == expected, 'First Lab public inputs differ from the frozen inputs')
    return {'schema': 'bace1-rsi-first-batch-v1', 'binding': COMMON, 'seed': seed, 'phase': 1,
            'baseline': baseline_info, 'input_sha256': hashes, 'arm': 'rsi', 'role': 'lab', 'round_number': 1}


def events_and_output(call):
    record = call / 'record'
    final = record / 'last-message.txt'
    text = runner.regular(final).read_text(encoding='utf-8', errors='replace') if final.exists() else ''
    events = record / 'events.jsonl'
    completed, usage, last_agent = False, None, None
    if events.exists():
        with runner.regular(events).open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get('type') == 'turn.completed':
                    completed, usage = True, event.get('usage')
                item = event.get('item')
                if event.get('type') == 'item.completed' and isinstance(item, dict) and item.get('type') == 'agent_message':
                    last_agent = item.get('text')
    # If the controller stopped between the final event and Codex's last-message
    # file, only use a completed native turn's own final agent message.
    if not text.strip() and isinstance(last_agent, str) and last_agent.strip():
        if completed:
            return last_agent, 'record/events.jsonl', completed, usage
        # A disconnected turn may have emitted a fully formed submission before
        # losing its terminal event. Preserve it for inspection; never replace it.
        try:
            validated_decision(last_agent)
        except ValueError:
            pass
        else:
            return last_agent, 'record/events.jsonl', completed, usage
    return text, 'record/last-message.txt', completed, usage


def seal(root, ident):
    call = root / CALL
    start = runner.oracle.document(runner.regular(call / 'started.json').read_bytes())
    require(start['identity'] == ident and start['native_model'] is True, 'Original first call plan differs')
    isolation = runner.oracle.document(runner.regular(call / 'isolation.json').read_bytes())
    policy, checked = isolation['policy'], isolation['verified']
    require(policy['windows']['sandbox'] == 'mxc' and policy['permissions']['blind']['network']['enabled'] is False
            and checked['owner_verified_writes'] is True and checked['configuration_network_enabled'] is False
            and checked['loopback_connections_from_sandbox'] == 0, 'Missing verified native offline sandbox evidence')
    text, response_source, completed, wire_usage = events_and_output(call)
    require(completed and text.strip(), 'First Lab has no completed native decision')
    decision = validated_decision(text)
    usage_path = call / 'usage.json'
    if not usage_path.is_file():
        # The native final and tokens may already exist if Python was interrupted
        # before round_call recorded its return value. Never invent CPU/wall time.
        usage_path = call / 'recovered-usage.json'
        if not usage_path.is_file():
            atomic_json(usage_path, dict(role='lab', arm='rsi', start_utc=start['start_utc'],
                        wall_seconds=None, cpu_seconds=None, usage=wire_usage, status='recovered-completed-turn',
                        model=runner.sandbox.MODELS['lab'][0], effort=runner.sandbox.MODELS['lab'][1]))
    usage = runner.oracle.document(runner.regular(usage_path).read_bytes())
    require(usage['arm'] == 'rsi' and usage['role'] == 'lab' and usage['usage'] == wire_usage
            and (usage['model'], usage['effort']) == runner.sandbox.MODELS['lab'],
            'Recorded Lab usage does not match its native turn')
    evidence = {name: file_hash(call / name) for name in ('isolation.json', 'started.json', usage_path.name)}
    for name in RECORD_FILES:
        path = call / 'record' / name
        if path.exists():
            evidence['record/' + name] = file_hash(path)
    require({'record/prompt.txt', 'record/events.jsonl', response_source} <= evidence.keys(),
            'Missing native first Lab evidence')
    public = tree_hashes(call / 'public')
    require(public == {**ident['input_sha256'], 'receipts.json': sha(b'[]')}, 'First Lab public inputs changed')
    failures = []
    archived = root / 'failed-attempts'
    if archived.exists():
        for attempt in sorted(runner.physical(archived).iterdir()):
            archived_usage = attempt / 'usage.json'
            failures.append({'path': attempt.relative_to(root).as_posix(),
                             'usage': runner.oracle.document(runner.regular(archived_usage).read_bytes())
                             if archived_usage.exists() else None})
    record = {**ident, 'call': CALL, 'decision': decision, 'response_source': response_source,
              'usage_file': usage_path.name, 'evidence_sha256': evidence, 'strategy': tree_hashes(call / 'strategy'),
              'public': public, 'earlier_attempts_without_decision': failures}
    atomic_json(root / CHECKPOINT, record)


def load_checkpoint(path, expected_sha256, *, registered, seed, inputs, baseline_info):
    path = Path(path).absolute()
    require(path == ROOT / CHECKPOINT, 'Only the original fixed owner checkpoint can be consumed')
    raw = runner.regular(path).read_bytes()
    require(sha(raw) == expected_sha256, 'First Lab checkpoint differs from independently recorded SHA-256')
    for key, value in COMMON.items():
        require(registered.receipt.get(key) == value, f'First Lab and judge registration differ on {key}')
    require('direct_formal_plan_sha256' not in registered.receipt, 'Incompatible superseded direct-formal plan')
    record = runner.oracle.document(raw)
    require(all(record.get(k) == v for k,v in identity(seed, inputs, baseline_info).items())
            and record['call'] == CALL, 'First Lab checkpoint belongs to a different run')
    call = ROOT / CALL
    text, source, completed, wire_usage = events_and_output(call)
    require(completed and source == record['response_source'] and validated_decision(text) == record['decision'],
            'First Lab native decision or its original order changed')
    require(record['usage_file'] in ('usage.json', 'recovered-usage.json'), 'Unknown usage source')
    allowed = {'isolation.json', 'started.json', record['usage_file'], *('record/' + n for n in RECORD_FILES)}
    hashes = record['evidence_sha256']
    require({'isolation.json', record['usage_file'], 'record/prompt.txt', 'record/events.jsonl', source}
            <= hashes.keys() <= allowed, 'Incomplete first Lab evidence')
    require(all(file_hash(call / f) == digest for f,digest in hashes.items()), 'First Lab evidence changed')
    require(record['strategy'] == tree_hashes(call / 'strategy') and record['public'] == tree_hashes(call / 'public')
            and record['public'] == {**record['input_sha256'], 'receipts.json': sha(b'[]')},
            'First Lab strategy, inputs or original empty receipt history changed')
    usage = runner.oracle.document(runner.regular(call / record['usage_file']).read_bytes())
    require(usage['usage'] == wire_usage, 'First Lab usage differs from the native event stream')
    if record['earlier_attempts_without_decision']:
        usage = {**usage, 'earlier_attempts_without_decision': record['earlier_attempts_without_decision']}
    return record['decision'], call / 'strategy', usage


def bootstrap(args):
    for key, filename in [('arm_plan_sha256', 'r02-rsi-arm.md'), ('pilot_plan_sha256', 'r02-pilot-baseline.md'),
                          ('preregistration_sha256', 'protocol-stratified-r02.md')]:
        require(file_hash(runner.HERE / filename) == COMMON[key], 'Frozen plan differs: ' + filename)
    registered = SimpleNamespace(receipt=COMMON)
    inputs = runner.read_public(runner.SEALED / RUN_ID / 'pools/candidates.csv', registered)
    baseline_info, baseline = runner.load_v0001()
    ident = identity(SEED, inputs, baseline_info)
    runner.physical(ROOT).mkdir(mode=0o700, exist_ok=True)
    checkpoint = ROOT / CHECKPOINT
    with writer_lock(ROOT):
        evidence, opposite, call = ROOT / 'rsi', ROOT / 'unavailable-arm', ROOT / CALL
        evidence.mkdir(mode=0o700, exist_ok=True)
        opposite.mkdir(mode=0o700, exist_ok=True)
        if not checkpoint.exists() and call.exists():
            text, _, completed, _ = events_and_output(call)
            usage_path = call / 'usage.json'
            status = runner.oracle.document(runner.regular(usage_path).read_bytes())['status'] if usage_path.exists() else None
            if text.strip() or (completed and status == 'finished'):
                seal(ROOT, ident)
            else:
                # Retry transport/preflight failures only. Retain their raw diagnostics
                # and cost separately; do not reuse any work or strategy they wrote.
                archive = ROOT / 'failed-attempts'
                archive.mkdir(mode=0o700, exist_ok=True)
                attempt = archive / f'{len(list(archive.iterdir())) + 1:05d}-lab'
                call.rename(attempt)
        if not checkpoint.exists():
            strategy = runner.prepare(inputs, call, [], None, 'rsi', baseline)
            atomic_json(call / 'started.json', {'start_utc': datetime.now(timezone.utc).isoformat(),
                        'native_model': True, 'identity': ident, 'call_seconds': args.call_seconds,
                        'controller_sha256': {p.name: file_hash(p) for p in
                        (Path(__file__), Path(runner.__file__), Path(runner.sandbox.__file__))}})
            try:
                runner.round_call('rsi', 'lab', SEED, call, evidence, opposite, strategy,
                                  inputs, args, False, runner.BASELINE_VERSION)
                seal(ROOT, ident)
            except BaseException as exc:
                atomic_json(call / 'failure.json', {'ended_utc': datetime.now(timezone.utc).isoformat(),
                            'error_type': type(exc).__name__, 'detail': str(exc)})
                raise
        digest = file_hash(checkpoint)
        decision, _, usage = load_checkpoint(checkpoint, digest, registered=registered, seed=SEED,
                                              inputs=inputs, baseline_info=baseline_info)
        return {'checkpoint': str(checkpoint), 'sha256': digest, 'action': decision['action'],
                'ordered_count': len(decision.get('ids', [])), 'usage': usage}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-model', action='store_true', required=True)
    p.add_argument('--call-seconds', type=float, default=3600)
    args = p.parse_args()
    args.endpoint = None
    if (os.name != 'nt' or not sys.flags.isolated or not sys.flags.dont_write_bytecode
            or 'RSI_TEST_MODEL_ENDPOINT' in os.environ or not math.isfinite(args.call_seconds) or args.call_seconds <= 0
            or any(runner.programs.inside(sys.executable, d) for d in [runner.ROOT, *runner.programs.temp_folders()])):
        raise runner.Refused('Use a trusted external native Windows Python -I -B and the native provider')
    print(runner.oracle.encode(bootstrap(args)), flush=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, runner.Refused) as exc:
        sys.exit('bace1 first batch: ' + str(exc))
