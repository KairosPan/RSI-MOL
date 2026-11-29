"""Owner entry point for a paired BACE1 experiment. Run with a trusted Python -I -B."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.dont_write_bytecode = True
sys.pycache_prefix = os.path.join(os.path.realpath(sys.executable), 'rsi-no-bytecode')
sys.path[:0] = [str(ROOT / 'control'), str(HERE)]
import arm_sandbox as sandbox
import evaluation as oracle
from rsi import programs
from rsi.codexrun import run_codex
from rsi.paths import Refused, is_link
from rsi.versions import VersionStore

SEALED = ROOT / 'sealed/bace1'
TARGETS = {
    'construct.fasta': 'dab4f20c21faf3e2f4d64f957d4b9443bfe18cf2528a25236f95fa09c5c1a3a4',
    '4DJX_A.pdb': 'a71726bcb5c4048b989bf132bb7dd99acd31d482df6d09bff974565f85b8a5a1',
    '4DJX_A.pdbqt': 'da5d094d26ad341cb19594da049b28bf939d252c43226d6b12cfb04fd03ece32',
    'pocket.json': 'b745f76823b0bb3c0af31e9e39e5190e40c5fc4eb34fec36d617cb231c02f1d9',
}
PUBLIC_HASH = '3c41d39d2157789999acc836a35796fa5d2f5496b2a5410d20710871283a487b'
TASK_HASH = '3fb339a7fa583668d56725f42f30974ac8cb41a71b8839444bde4e2b26dd38ec'
BASELINE_VERSION = 'V0001'
BASELINE_TREE = 'aa229be8bdafe56e89eb25fa1c18b01693355bc9'
LAB = ('Choose the next ordered batch or stop. Your final message must be exactly one JSON object: '
       '{"action":"query","ids":["..."]} or {"action":"stop","report":"your final report and reason"}. '
       'You may use the available local tools. The owner queries the oracle after your call ends.')
META = ('You are the RSI Meta agent. Review this arm’s public receipts and strategy. You may rewrite its '
        'strategy, code, notes or instructions. Leave durable changes in strategy/. Summarize the changes.')
STATIC = ('Start from these fixed instructions every round. You can compute in the scratch directory; '
          'the only evidence carried between calls is the ordered four-field receipt history.')


def physical(path):
    if any(is_link(p) for p in (path, *path.parents)):
        raise Refused(f'An input or runtime directory has a reparse point: {path}')
    return path


def regular(path):
    physical(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Refused(f'Expected a single-link regular file: {path}')
    return path


def copy_strategy(old, new):
    """The prior Windows job has already been killed. Copy only plain directory/file content."""
    physical(old)
    for path in old.iterdir():
        physical(path)
        dest = new / path.name
        if path.is_dir():
            dest.mkdir()
            copy_strategy(path, dest)
        else:
            shutil.copyfile(regular(path), dest)


def write(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)


def read_public(candidates=None, registered=None):
    if (registered is None) != (candidates is None):
        raise Refused('A registered round requires its own public --candidates file and registration.')
    paths = {'task.md': ROOT / 'tasks/bace1-blind/task.md',
             'candidates.csv': candidates if registered else SEALED / 'formal/candidates.csv',
             **{name: HERE / 'target' / name for name in TARGETS}}
    data = {name: regular(path).read_bytes() for name, path in paths.items()}
    digests = {**TARGETS, 'candidates.csv': PUBLIC_HASH}
    if registered is not None:
        digests.update({'candidates.csv': registered.receipt['public_sha256'], 'task.md': TASK_HASH})
    for name, expected in digests.items():
        if hashlib.sha256(data[name]).hexdigest() != expected:
            raise Refused(f'The public freeze for {name} changed.')
    if registered is not None:
        oracle.csv_rows(data['candidates.csv'], ['blind_id', 'smiles'], 500, exact=True)
    return data


def load_v0001():
    """Read the frozen Lab files from the version store independently of the live work directory."""
    store = VersionStore(ROOT / 'versions/lab.git')
    commit = store.resolve(BASELINE_VERSION)
    tree = store.tree_of(commit)
    if tree != BASELINE_TREE:
        raise Refused(f'{BASELINE_VERSION} does not match the registered Lab tree.')
    with tempfile.TemporaryDirectory(prefix='v0001-', dir=physical(SEALED)) as tmp:
        workspace = Path(tmp)
        store.checkout(commit, workspace)
        files = {p.relative_to(workspace).as_posix(): regular(p).read_bytes()
                 for p in workspace.rglob('*') if not physical(p).is_dir()}
        if store.tree_of_dir(workspace) != tree:
            raise Refused('The restored initial Lab workspace differs from the registered tree.')
    return {'version': BASELINE_VERSION, 'commit': commit, 'tree': tree}, files


def folders(call):
    call.mkdir()
    for name in ('work', 'work/.tmp', 'public', 'home'):
        (call / name).mkdir()


def protected(arm_root, opposite):
    return {'owner': ROOT / 'owner', 'judge': HERE / 'judge', 'sealed_cache_and_maps': SEALED,
            'mapping': SEALED / 'formal', 'pilot': SEALED / 'pilot_01', 'judge_cache': SEALED / 'judge',
            'opposite_arm': opposite, 'historical_records': ROOT / 'records', 'other_calls': arm_root,
            'generic_workspace': ROOT / 'work', 'generic_memory': ROOT / 'memory'}


def isolation():
    physical(SEALED).mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(prefix='isolation-', dir=SEALED) as scratch:
        folder = Path(scratch)
        opposite = folder / 'other-arm'
        opposite.mkdir()
        for arm, role in (('static', 'lab'), ('rsi', 'lab'), ('rsi', 'meta')):
            call = folder / (arm + '-' + role)
            folders(call)
            strategy = None if arm == 'static' else call / 'strategy'
            if strategy:
                strategy.mkdir()
            measured = sandbox.check_profile(ROOT, call / 'home', call / 'work', call / 'public', strategy,
                                             role, protected(folder, opposite))
            results.append(dict(arm=arm, role=role, probes=measured))
    stamp = datetime.now(timezone.utc)
    path = SEALED / ('isolation-' + stamp.strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    write(path, dict(at=stamp.isoformat(), passed=True, code=source_hashes(), results=results))
    print(oracle.encode(dict(passed=True, record=str(path), results=results)), flush=True)


def source_hashes():
    from rsi import codexrun, processes
    return {p.name: sandbox.sha(p) for p in (Path(__file__), Path(sandbox.__file__), Path(oracle.__file__),
            Path(codexrun.__file__), Path(processes.__file__), Path(programs.native_codex(ROOT)))}


def prepare(data, call, history, prior, arm, baseline=None):
    folders(call)
    public = call / 'public'
    for name, content in data.items():
        (public / name).write_bytes(content)
    write(public / 'receipts.json', history)
    strategy = None
    if arm == 'rsi':
        strategy = call / 'strategy'
        strategy.mkdir()
        if prior:
            copy_strategy(prior, strategy)
    if baseline is not None and prior is None:
        folder = strategy if strategy is not None else call / 'work'
        for name, content in baseline.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return strategy


def round_call(arm, role, seed, call, evidence, opposite, strategy, data, args, rejected, baseline_version=None):
    work, home, public = (call / name for name in ('work', 'home', 'public'))
    policy = sandbox.config(ROOT, work, public, strategy, role, args.endpoint)
    checks = sandbox.check_profile(ROOT, home, work, public, strategy, role, protected(evidence, opposite))
    write(call / 'isolation.json', {'policy': policy, 'verified': checks})
    prompt = data['task.md'].decode('utf-8-sig') + '\n\n' + (META if role == 'meta' else LAB)
    prompt += f'\nPair seed: {seed}\nPublic files including receipts.json: {public}\n'
    prompt += (STATIC if strategy is None else f'Your durable strategy/ directory is {strategy}. '
               'Read any instructions and code left there by this arm and save changes there.')
    if baseline_version:
        lab = strategy if strategy is not None else work
        prompt += (f'\nThe starting Lab workspace is {baseline_version}. Read {lab / "AGENTS.md"} and '
                   f'use the workspace files in {lab} subject to this frozen blind task. The public files '
                   'and receipts.json provide the inputs. The offline sandbox settings and the required '
                   'response format take precedence over workspace defaults. Literature and shared memory '
                   'are disabled for both arms.')
    if rejected:
        prompt += '\nThe preceding batch contained an invalid blind ID. The oracle returned no receipts.'
    with tempfile.TemporaryDirectory(prefix='session-', dir=home) as session:
        session_home = Path(session)
        if args.endpoint is None:
            # Provider credentials, refreshed tokens and Codex databases all leave with this private session.
            source = ROOT / ('codex-home-meta' if role == 'meta' else 'codex-home') / 'auth.json'
            shutil.copyfile(regular(source), session_home / 'auth.json')
        start = time.monotonic()
        stamp = datetime.now(timezone.utc).isoformat()
        result = run_codex(home=session_home, cwd=work, prompt=prompt, config=policy, record_dir=call / 'record',
                           timeout=args.call_seconds, root=ROOT, clean_session=True)
        write(call / 'usage.json', dict(role=role, arm=arm, start_utc=stamp, wall_seconds=time.monotonic()-start,
                                        cpu_seconds=result.cpu_seconds, usage=result.usage, status=result.status,
                                        model=policy['model'], effort=policy['model_reasoning_effort']))
    if result.status != 'finished':
        raise Refused(f'{role} call {call.name} {result.status}; inspect its owner-only record.')
    return result.last_message


def run_arm(arm, pair, db, seed, inputs, args, baseline=None, opposite=None, first=None):
    evidence = pair / arm
    if opposite is None:
        opposite = pair / ('static' if arm == 'rsi' else 'rsi')
    history, prior, n, rejected = [], None, 0, False
    try:
        while True:
            n += 1
            if n == 1 and first is not None:
                decision, prior, _ = first
                call = evidence / '00001-checkpoint'
                call.mkdir()
            else:
                for role in (('meta', 'lab') if n > 1 and arm == 'rsi' else ('lab',)):
                    call = evidence / f'{n:05d}-{role}'
                    strategy = prepare(inputs, call, history, prior, arm, baseline)
                    text = round_call(arm, role, seed, call, evidence, opposite, strategy, inputs, args, rejected,
                                      BASELINE_VERSION if baseline is not None else None)
                    prior = strategy
                decision = oracle.document(text)
            if isinstance(decision, dict) and decision.get('action') == 'stop':
                if set(decision) != {'action','report'} or not isinstance(decision['report'], str) or not decision['report'].strip():
                    raise Refused('A voluntary stop requires an explicit written report.')
                oracle.finish(db, arm, 'voluntary-stop')
                return
            if not isinstance(decision, dict) or set(decision) != {'action','ids'} or decision['action'] != 'query':
                raise Refused('Lab returned a malformed oracle request.')
            try:
                receipts = oracle.submit(db, arm, {'batch_id': f'batch-{n}', 'ids': decision['ids']})
            except oracle.OutOfPool:
                rejected = True
                write(call / 'rejection.json', {'reason': 'out-of-pool', 'receipts': 0})
                continue
            rejected = False
            history.extend(oracle.read_receipt(oracle.encode(item)) for item in receipts)
            write(call / 'returned-receipts.json', receipts)
    except BaseException:
        oracle.finish(db, arm, 'interrupted')
        raise


def run_registered(args, *, single):
    if os.name != 'nt' or not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        raise Refused('Start the native Windows controller with a trusted Python -I -B.')
    if 'RSI_TEST_MODEL_ENDPOINT' in os.environ or not args.call_seconds > 0 or not args.call_seconds < float('inf'):
        raise Refused('Refused test-provider override or invalid per-call timeout.')
    db = regular(args.db.absolute())
    if not db.is_relative_to(SEALED):
        raise Refused(f'The evaluation database must be under {SEALED}.')
    registered = oracle.read_registration(getattr(args, 'registration', None), getattr(args, 'registration_sha256', None))
    selected = ('rsi',) if single else oracle.ARMS
    allowed = registered.receipt.get('initial_arms') if registered else None
    if (single or allowed is not None) and list(selected) != allowed:
        raise Refused('Requested arms differ from the external registration.')
    measured = registered is not None and registered.receipt.get('pilot_policy') == 'measure_only'
    first_path = getattr(args, 'first_batch', None)
    first_sha = getattr(args, 'first_batch_sha256', None)
    if (first_path is not None) != measured or (first_sha is not None) != measured:
        raise Refused('The registered RSI baseline-measurement run requires --first-batch and --first-batch-sha256.')
    with closing(oracle.connect(db)) as conn:
        meta, truth = oracle.frozen(conn)
        for arm in oracle.ARMS:
            status, count, *_ = oracle.history(conn, arm, truth)
            if status != 'unknown' or count:
                raise Refused('A new run requires a fresh, unused experiment database.')
    judge_environment = oracle.admitted_pair_environment(meta['config'], registered)
    data = read_public(getattr(args, 'candidates', None), registered)
    public_hash = hashlib.sha256(data['candidates.csv']).hexdigest()
    if meta['config']['public_csv_sha256'] != public_hash:
        raise Refused('The evaluator and public candidate freeze differ.')
    # Name the run by the registered phase/seed. Parallel launches cannot reuse or overwrite existing evidence.
    key_fields = [meta['phase'], meta['seed']]
    baseline_info, baseline = None, None
    if judge_environment['gpu_family'] == 'B200':
        baseline_info, baseline = load_v0001()
        key_fields.extend([meta['config']['lock_sha256'], baseline_info['tree']])
    first = None
    if measured:
        from rsi_first_batch import load_checkpoint
        first = load_checkpoint(regular(first_path.absolute()), first_sha, registered=registered, seed=meta['seed'],
                                inputs=data, baseline_info=baseline_info)
        # Both partition alternatives reserve one continuation for this same first decision.
        key_fields.append(first_sha)
    elif registered is not None:
        key_fields.append(registered.sha256)
    if first is None or first[0]['action'] != 'stop':
        if args.endpoint is None:
            for home in ('codex-home', 'codex-home-meta'):
                regular(ROOT / home / 'auth.json')
        else:
            sandbox.config(ROOT, ROOT / 'work', SEALED, None, 'lab', args.endpoint)
    key = hashlib.sha256(oracle.encode(key_fields).encode()).hexdigest()[:24]
    directory = physical(SEALED / 'runs')
    directory.mkdir(exist_ok=True)
    pair = directory / key
    pair.mkdir()
    for arm in selected:
        (pair / arm).mkdir()
    round_evidence = {}
    if registered:
        round_evidence.update(round_registration_sha256=registered.sha256, judge_run_id=registered.receipt['run_id'],
                              formal_receipts_sha256=meta['config']['formal_receipts_sha256'])
        round_evidence['pilot_receipts_sha256'] = meta['config']['pilot_receipts_sha256']
        if measured:
            for name in ('pilot_plan_sha256', 'pilot_manifest_sha256', 'pilot_summary_sha256', 'pilot_hits', 'pilot_n', 'p0'):
                round_evidence[name] = meta['config'][name]
            round_evidence.update(admission='completion_only', first_batch_sha256=first_sha)
    write(pair / 'registration.json', dict(phase=meta['phase'], seed=meta['seed'], models=sandbox.MODELS,
          mode='single-arm' if single else 'paired', selected_arms=list(selected),
          **({'lab_baseline': baseline_info} if baseline_info else {}),
          **round_evidence,
          judge_gpu=judge_environment['gpu'], judge_driver=judge_environment['driver'],
          judge_lock_sha256=meta['config']['lock_sha256'],
          judge_environment_sha256=oracle.sha(oracle.encode(judge_environment).encode()),
          inference=args.endpoint or 'native OpenAI provider, owner transport', public_sha256=public_hash,
          input_hashes={k: hashlib.sha256(v).hexdigest() for k,v in data.items()},
          code_hashes=source_hashes(), call_seconds=args.call_seconds))
    if single:
        unavailable = pair / 'unavailable-arm'
        unavailable.mkdir()
        start = time.monotonic()
        try:
            run_arm('rsi', pair, db, meta['seed'], data, args, baseline, opposite=unavailable, first=first)
        finally:
            result = oracle.trace(db, 'rsi')
            calls = [{'call': '00001-lab', **first[2], 'checkpoint_sha256': first_sha}] if first else []
            for folder in sorted((pair / 'rsi').iterdir(), key=lambda p: (p.name.split('-')[0], 'meta' not in p.name)):
                if folder.name == '00001-checkpoint':
                    continue
                usage = folder / 'usage.json'
                record = oracle.document(regular(usage).read_bytes()) if usage.is_file() else {'status': 'unrecorded'}
                calls.append({'call': folder.name, **record})
            result.update(mode='single-arm', resources=dict(controller_wall_seconds=time.monotonic()-start, calls=calls))
            if first:
                result.update(admission='completion_only', first_batch_sha256=first_sha)
            write(pair / 'rsi-report.json', result)
        print(oracle.encode(result))
        return
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(run_arm, arm, pair, db, meta['seed'], data, args, baseline) for arm in oracle.ARMS]
        for future in futures:
            future.result()
    print(oracle.encode(oracle.report(db)))


def run_pair(args):
    return run_registered(args, single=False)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='command', required=True)
    commands.add_parser('check', help='Run native offline isolation checks using only disposable controls.')
    pair = commands.add_parser('pair', help='Run both arms of a new, pilot-admitted owner database concurrently.')
    arm = commands.add_parser('arm', help='Run only the preregistered RSI arm on its own.')
    arm.add_argument('--arm', choices=('rsi',), required=True)
    arm.add_argument('--first-batch', type=Path, help='private committed first Lab checkpoint for the registered RSI run')
    arm.add_argument('--first-batch-sha256', help='owner-recorded SHA-256 of the committed first Lab checkpoint')
    for run in (pair, arm):
        run.add_argument('db', type=Path)
        run.add_argument('--registration', type=Path, help='owner-only r02 registration receipt')
        run.add_argument('--registration-sha256', help='independently frozen SHA-256 of the r02 registration receipt')
        run.add_argument('--candidates', type=Path, help='registered r02 public file with only blind_id and smiles')
        mode = run.add_mutually_exclusive_group(required=True)
        mode.add_argument('--native-model', action='store_true', help='Explicitly permit owner-side OpenAI inference.')
        mode.add_argument('--endpoint', help='Owner-provisioned fixed local Responses inference endpoint.')
        run.add_argument('--call-seconds', type=float, default=3600)
    args = p.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode or os.name != 'nt':
        raise Refused('Use a trusted Windows Python 3.11+ with -I -B.')
    if programs.inside(sys.executable, ROOT) or any(programs.inside(sys.executable, d) for d in programs.temp_folders()):
        raise Refused('Select a trusted interpreter outside the RSI root and shared temporary folders.')
    if args.command == 'check':
        isolation()
    elif args.command == 'pair':
        run_pair(args)
    else:
        run_registered(args, single=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, Refused) as exc:
        sys.exit('bace1: ' + str(exc))
