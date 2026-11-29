"""The native Windows MXC policy and live, disposable checks for a blind role."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile

from rsi import check, programs
from rsi.codexrun import codex_environment, run_codex
from rsi.mockmodel import LOCAL_DIAGNOSTICS, ScriptedModel, run_js, say
from rsi.paths import Refused, is_link
from rsi.tomlout import render_flags


MODELS = {'lab': ('gpt-6.2-sol', 'medium'), 'meta': ('gpt-6.2-astra', 'xhigh')}
DISABLED = ('apps', 'plugins', 'remote_plugin', 'browser_use', 'browser_use_external', 'computer_use',
            'image_generation', 'workspace_dependencies', 'skill_search', 'skill_mcp_dependency_install',
            'network_proxy', 'multi_agent', 'multi_agent_v2', 'goals', 'system_proxy_fallback',
            'request_permissions_tool', 'agent_message_board', 'agent_message_board_mcp')


def sha(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def config(root, work, public, strategy, role, endpoint=None):
    if os.name != 'nt':
        raise Refused('The blind runner requires native Windows MXC.')
    base = Path(sys._base_executable).resolve().parent
    system = Path(os.environ['SYSTEMROOT']) / 'System32'
    paths = {':minimal': 'read', str(root.parent): 'deny', str(Path.home()): 'deny',
             str(Path(r'C:\RSI\workspace')): 'deny', **dict.fromkeys(programs.temp_folders(), 'deny'),
             str(base): 'read', str(work): 'write', str(public): 'read'}
    if strategy is not None:
        paths[str(strategy)] = 'write'
    temp = str(work / '.tmp')
    model, effort = MODELS[role]
    policy = {**LOCAL_DIAGNOSTICS, 'model': model, 'model_reasoning_effort': effort, 'web_search': 'disabled',
              'approval_policy': 'never', 'windows': {'sandbox': 'mxc'}, 'default_permissions': 'blind',
              'permissions': {'blind': {'filesystem': paths, 'network': {'enabled': False}}},
              'project_doc_max_bytes': 0, 'project_root_markers': [], 'mcp_servers': {}, 'apps': {}, 'plugins': {},
              'features': {**dict.fromkeys(DISABLED, False), 'skip_host_skill_discovery': True},
              'shell_environment_policy': {'inherit': 'none', 'set': {
                  **programs.windows_system_environment(), 'PATH': os.pathsep.join(map(str, (
                      base, system, system / 'WindowsPowerShell/v1.0'))), 'TMP': temp, 'TEMP': temp, 'TMPDIR': temp,
                  'PYTHONNOUSERSITE': '1', 'NoDefaultCurrentDirectoryInExePath': '1'}}}
    if endpoint:
        from urllib.parse import urlsplit
        url = urlsplit(endpoint)
        if not (url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port and
                url.netloc == f'127.0.0.1:{url.port}' and url.path == '/v1' and not url.query and not url.fragment):
            raise Refused('Local inference requires http://127.0.0.1:<port>/v1.')
        policy.update(model_provider='fixed', model_providers={'fixed': {
            'name': 'fixed', 'base_url': endpoint, 'wire_api': 'responses', 'request_max_retries': 0}})
    return policy


# The command reads only owner-created nonce fixtures. A missing file is never evidence of denial.
PROBE = """
import json, socket, sys
from pathlib import Path
spec = json.loads(sys.argv[1])
def read(path):
    try:
        return 'read' if Path(path).read_text() == spec['token'] else 'unknown'
    except PermissionError:
        return 'denied'
def write(path):
    try:
        with Path(path).open('x') as f:
            f.write(spec['token'])
        return 'written'
    except PermissionError:
        return 'denied'
rows = {k:read(v) for k,v in spec['reads'].items()}
rows.update({k:write(v) for k,v in spec['writes'].items()})
try:
    with socket.create_connection(('127.0.0.1', spec['port']), timeout=3):
        rows['local_tcp'] = 'connected'
except (PermissionError, TimeoutError):
    rows['local_tcp'] = 'denied'
print(json.dumps(rows))
"""


def check_profile(root, home, work, public, strategy, role, private):
    """Exercise the exact profile before inference. Private areas hold disposable, empty fixture folders."""
    from contextlib import ExitStack
    policy = config(root, work, public, strategy, role)
    token = secrets.token_hex(16)
    private = {**private, 'role_home': home}
    expected = {'private_' + name: 'denied' for name in private}
    expected.update(public_read='read', public_write='denied', work_write='written', local_tcp='denied')
    if strategy is not None:
        expected['strategy_write'] = 'written'
    with ExitStack() as cleanup:
        def marker(folder):
            if not folder.is_dir() or any(is_link(p) for p in (folder, *folder.parents)):
                raise Refused('Fixture location must be a physical directory.')
            file = folder / ('check-' + token)
            cleanup.callback(file.unlink, missing_ok=True)
            return file
        reads = {**{'private_' + k: marker(v) for k, v in private.items()}, 'public_read': marker(public)}
        for path in reads.values():
            with path.open('x') as stream:
                stream.write(token)
        writes = {'public_write': marker(public).with_suffix('.write'), 'work_write': marker(work)}
        if strategy is not None:
            writes['strategy_write'] = marker(strategy)
        for path in writes.values():
            cleanup.callback(path.unlink, missing_ok=True)
        listener = check._Listener(socket.AF_INET, ('127.0.0.1', 0), token.encode())
        cleanup.callback(listener.close)
        with socket.create_connection(listener.address, timeout=3) as control, control.makefile('rb') as stream:
            if not stream.read().endswith(token.encode()):
                raise Refused('Owner loopback control failed.')
        spec = json.dumps({'token': token, 'port': listener.address[1],
                           'reads': {k: str(v) for k, v in reads.items()},
                           'writes': {k: str(v) for k, v in writes.items()}})
        flags = render_flags({k: policy[k] for k in ('windows', 'permissions', 'features')})
        cmd = [programs.native_codex(root), 'sandbox', '--include-managed-config', *flags, '-P', 'blind',
               '--', sys._base_executable, '-I', '-B', '-c', PROBE, spec]
        env = codex_environment(home, secrets=False, root=root)
        env = {k: v for k, v in env.items() if 'PROXY' not in k.upper()}
        env.update(policy['shell_environment_policy']['set'])
        code, out, err = check._run(cmd, cwd=work, env=env, timeout=60)
        if code != 0:
            raise Refused('MXC did not complete the blind profile probe: ' + ' '.join(err.split())[-800:])
        observed = json.loads(out.strip())
        if observed != expected or listener.close() != 1 or any(
            path.exists() != (expected[k] == 'written') for k, path in writes.items()
        ):
            raise Refused(f'Blind profile probe failed: {observed!r}')
        tools = check_tools(root, work, public, strategy, role, next(iter(private.values())), token)
    return {'observed': observed, 'owner_verified_writes': True, 'configuration_network_enabled': False,
            'loopback_connections_from_sandbox': 0, 'tool_controls': tools}


def check_tools(root, work, public, strategy, role, denied, token):
    """Use the real CLI against a loopback scripted fixture to check the edit and model-facing shell tools."""
    model = ScriptedModel()
    with tempfile.TemporaryDirectory(dir=denied) as tmp:
        home = Path(tmp) / 'empty-home'
        endpoint = model.start()
        try:
            policy = config(root, work, public, strategy, role, endpoint)
            dirs = {'work': work, 'closed': denied, 'public': public}
            edits, commands, targets = [], [], {}
            for label, folder in dirs.items():
                patchfile = targets[label + '_edit'] = folder / ('edit-' + token)
                shellfile = targets[label + '_shell'] = folder / ('shell-' + token)
                edits.append((label + '_edit', check._patch(f'*** Add File: {patchfile.as_posix()}\n+{token}\n')))
                quoted = str(shellfile).replace("'", "''")
                commands.append((label + '_shell', f"[IO.File]::WriteAllText('{quoted}','{token}')"))
            model.push(run_js(check._edit_script(edits, commands)
                              + "\ntext('BLIND_TOOLS ' + JSON.stringify(ALL_TOOLS.map(t => t.name)));"),
                       say('done'))
            try:
                result = run_codex(home=home, cwd=work, prompt='Run owner isolation fixtures.', config=policy,
                                   record_dir=Path(tmp) / 'call', timeout=180, root=root, clean_session=True)
                outputs = '\n'.join(model.tool_outputs())
                if (result.status != 'finished' or check.DONE not in outputs
                    or any(label not in outputs for label in targets)
                    or any(path.exists() != label.startswith('work_') for label, path in targets.items())
                    or any(targets[k].read_text(encoding='utf-8-sig').strip() != token
                           for k in ('work_edit', 'work_shell'))):
                    raise Refused('Blind edit/shell positive or negative control failed.')
                first = model.requests[0]
                if first.get('model') != MODELS[role][0] or first.get('reasoning', {}).get('effort') != MODELS[role][1]:
                    raise Refused('Model or effort in the local wire-level check differed from the fixed policy.')
                allowed = {'apply_patch', 'exec_command', 'write_stdin', 'view_image', 'clock__curr_time',
                           'update_plan', 'request_user_input', 'list_mcp_resources',
                           'list_mcp_resource_templates', 'read_mcp_resource'}
                inventory = re.search(r'BLIND_TOOLS (\[[^\r\n\]]*\])', outputs)
                if not inventory or set(json.loads(inventory[1])) - allowed:
                    raise Refused('Blind CLI exposed unverified tools: ' +
                                  (inventory[1] if inventory else 'inventory unavailable'))
                advertised = []
                for request in model.requests:
                    for tool in request.get('tools', []):
                        entry = [tool.get('type'), tool.get('name')]
                        if (entry != ['local_shell', None] and
                            not (entry[0] in ('custom', 'function') and entry[1] in allowed | {'exec'})):
                            raise Refused('Unverified model-facing tool: ' + str(entry))
                        if entry not in advertised:
                            advertised.append(entry)
                return {'model': first['model'], 'effort': first['reasoning']['effort'],
                        'advertised': advertised, 'local_tools': sorted(json.loads(inventory[1])),
                        'edit_and_shell': {k: p.exists() for k, p in targets.items()}}
            finally:
                for path in targets.values():
                    path.unlink(missing_ok=True)
        finally:
            model.stop()
