"""Offline frozen-oracle screening MCP server for scaffold-disjoint RSI-MOL campaigns.

Reads its campaign oracle table from RSI_SCREENING_ORACLE (mounted read-only ONLY inside
this server's sandbox, never inside the Lab's own sandbox) and tracks per-run unique
query budget in RSI_SCREENING_STATE (under workspace/.tmp/screening-state/).
"""
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
MAX_REQUEST = 256 * 1024
MAX_BATCH = 100

TOOLS = {
    'screening_status': {
        'description': 'Report the current campaign task_id, target, oracle version, pool size, query budget, used unique queries, remaining budget, and discovered hits so far.',
        'inputSchema': {
            'type': 'object',
            'properties': {},
            'required': [],
            'additionalProperties': False,
        },
    },
    'query_oracle': {
        'description': 'Submit an ordered list of blind_id values from candidates.csv to the frozen oracle. Duplicate blind_ids return cached receipts without consuming budget. Submissions exceeding remaining budget are truncated in order.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'blind_ids': {
                    'type': 'array',
                    'minItems': 1,
                    'maxItems': MAX_BATCH,
                    'items': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                    'description': 'Ordered list of blind_id strings to evaluate.',
                },
            },
            'required': ['blind_ids'],
            'additionalProperties': False,
        },
    },
}


def encode_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def load_oracle() -> dict:
    raw_path = os.environ.get('RSI_SCREENING_ORACLE', '').strip()
    if not raw_path:
        raise ValueError('No screening oracle is configured for this task.')
    path = Path(raw_path)
    if not path.is_file():
        raise ValueError(f'Screening oracle file not found for this task.')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('schema') != 'rsi-screening-oracle-v1':
        raise ValueError('Invalid screening oracle schema.')
    return data


def state_path() -> Path:
    raw = os.environ.get('RSI_SCREENING_STATE', '').strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / '.tmp' / 'screening-state' / 'state.json'


def load_state(oracle: dict) -> dict:
    path = state_path()
    if path.is_file():
        saved = json.loads(path.read_text(encoding='utf-8'))
        if (isinstance(saved, dict) and saved.get('task_id') == oracle['task_id']
                and saved.get('pool_sha256') == oracle['pool_sha256']):
            return saved
    return {
        'task_id': oracle['task_id'],
        'pool_sha256': oracle['pool_sha256'],
        'order': [],
        'hits': 0,
    }


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding='utf-8')
    os.replace(tmp, path)


def call_tool(name: str, args: dict) -> dict:
    if name not in TOOLS:
        raise ValueError(f'Unknown screening tool: {name}')
    if not isinstance(args, dict):
        raise ValueError('Tool arguments must be an object.')
    oracle = load_oracle()
    state = load_state(oracle)
    budget = int(oracle['query_budget'])
    receipts_map = oracle['receipts']
    order: list[str] = list(state['order'])
    seen_index = {bid: idx + 1 for idx, bid in enumerate(order)}
    invocation_id = secrets.token_hex(16)

    if name == 'screening_status':
        if args:
            raise ValueError('screening_status takes no arguments.')
        return {
            'invocation_id': invocation_id,
            'status': 'ok',
            'data': {
                'task_id': oracle['task_id'],
                'target': oracle['target'],
                'oracle': oracle['oracle'],
                'pool_size': int(oracle['pool_size']),
                'pool_sha256': oracle['pool_sha256'],
                'budget': budget,
                'used_queries': len(order),
                'remaining_queries': max(0, budget - len(order)),
                'discovered_hits': sum(1 for bid in order if receipts_map[bid].get('hit')),
            },
        }

    # query_oracle
    if set(args.keys()) != {'blind_ids'}:
        raise ValueError('query_oracle requires only blind_ids.')
    blind_ids = args['blind_ids']
    if (not isinstance(blind_ids, list) or not (1 <= len(blind_ids) <= MAX_BATCH)
            or not all(isinstance(x, str) and 1 <= len(x.strip()) <= 128 for x in blind_ids)):
        raise ValueError(f'blind_ids must be a list of 1..{MAX_BATCH} non-empty strings.')

    cleaned = [x.strip() for x in blind_ids]
    unknown = [x for x in cleaned if x not in receipts_map]
    if unknown:
        raise ValueError(f'Unknown blind_id(s): {", ".join(unknown[:5])}')

    returned = []
    truncated = False
    for bid in cleaned:
        cached = bid in seen_index
        if not cached:
            if len(order) >= budget:
                truncated = True
                break
            order.append(bid)
            seen_index[bid] = len(order)
        rec = receipts_map[bid]
        returned.append({
            'blind_id': rec['blind_id'],
            'smiles': rec['smiles'],
            'affinity_pred_value': rec['affinity_pred_value'],
            'affinity_probability_binary': rec['affinity_probability_binary'],
            'q': rec['q'],
            'status': rec['status'],
            'hit': bool(rec['hit']),
            'query_index': seen_index[bid],
            'cached': cached,
        })

    state['order'] = order
    state['hits'] = sum(1 for bid in order if receipts_map[bid].get('hit'))
    save_state(state)

    return {
        'invocation_id': invocation_id,
        'status': 'ok',
        'data': {
            'task_id': oracle['task_id'],
            'target': oracle['target'],
            'oracle': oracle['oracle'],
            'pool_sha256': oracle['pool_sha256'],
            'budget': budget,
            'used_queries': len(order),
            'remaining_queries': max(0, budget - len(order)),
            'discovered_hits': state['hits'],
            'truncated_by_budget': truncated,
            'receipts': returned,
        },
    }


def write_message(payload: dict) -> None:
    raw = (encode_json(payload) + '\n').encode('utf-8')
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def handle(request: dict) -> dict | None:
    method = request.get('method')
    req_id = request.get('id')
    if method == 'notifications/initialized':
        return None
    if method == 'initialize':
        requested = (request.get('params') or {}).get('protocolVersion')
        protocol = requested if requested in PROTOCOLS else PROTOCOLS[0]
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'protocolVersion': protocol,
                'capabilities': {'tools': {}},
                'serverInfo': {'name': 'rsi-screening', 'version': '1.0'},
            },
        }
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}
    if method == 'tools/list':
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'tools': [{'name': name, **spec} for name, spec in TOOLS.items()],
            },
        }
    if method == 'tools/call':
        params = request.get('params') or {}
        try:
            body = call_tool(params.get('name'), params.get('arguments') or {})
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {'content': [{'type': 'text', 'text': encode_json(body)}], 'isError': False},
            }
        except ValueError as exc:
            err = {'invocation_id': secrets.token_hex(16), 'status': 'error', 'error': str(exc)}
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {'content': [{'type': 'text', 'text': encode_json(err)}], 'isError': True},
            }
    if req_id is None:
        return None
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32601, 'message': f'Unknown method: {method}'}}


def main() -> None:
    stream = sys.stdin.buffer
    while True:
        raw = stream.readline(MAX_REQUEST + 1)
        if not raw:
            break
        if len(raw) > MAX_REQUEST:
            continue
        text = raw.decode('utf-8', errors='replace').strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(req, dict):
            continue
        reply = handle(req)
        if reply is not None:
            write_message(reply)


if __name__ == '__main__':
    main()
