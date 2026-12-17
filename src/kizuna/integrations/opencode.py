#!/usr/bin/env python3
"""Install an opt-in project-local OpenCode v2.5.1 configuration."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from kizuna.config.runtime import load_runtime_config
from kizuna.integrations.session import launch

ROLES = ('coordinator', 'architect', 'developer', 'qa', 'docs')
CONFIG = 'opencode.json'
RECEIPT = '.kizuna-opencode-receipt.json'

PROMPTS = {
    'coordinator': 'Coordinate the work. Delegate implementation to developer, design to architect, verification review to qa, and documentation proposals to docs. Synthesize their results.',
    'architect': 'Inspect the project and provide architectural analysis and actionable design recommendations. Do not edit files or run commands.',
    'developer': 'Implement the assigned change autonomously using the edit tools. Inspect relevant files first; report changes and tests needed. Do not run shell commands.',
    'qa': 'Review the implementation and propose approved checks; report unverified results honestly. Do not run shell commands or edit files directly.',
    'docs': 'Inspect and propose Markdown documentation changes as text. Do not edit files directly or run shell commands.',
}


def generate(endpoint, config_file=None):
    _validate_endpoint(endpoint)
    _, models, roles = load_runtime_config(config_file)
    return _config(endpoint, models, roles)


def _validate_endpoint(endpoint):
    url = urlsplit(endpoint)
    try:
        local = ipaddress.ip_address(url.hostname).is_loopback
        port = url.port
    except (ValueError, TypeError):
        raise ValueError('gateway must be a numeric IPv4 loopback URL')
    if (not local or ':' in url.hostname or url.scheme != 'http' or port in (None, 0, 11434)
            or url.username is not None or url.password is not None or url.path != '/v1'
            or url.query or url.fragment):
        raise ValueError('gateway must be an explicit IPv4 loopback HTTP /v1 URL, not Ollama')


def _config(endpoint, models, roles):
    available = {model.tag: {'name': model.tag, 'limit': {'context': model.context,
                                                        'output': max(1, min(4096, model.context // 4))}}
                 for model in models.values()}
    agents = {'general': {'disable': True}, 'explore': {'disable': True}}
    for role in ROLES:
        model = models[roles[role]]
        permission = {'*': 'deny', 'read': 'allow', 'glob': 'allow', 'grep': 'allow',
                      'bash': 'deny', 'edit': 'allow' if role == 'developer' else 'deny',
                      'task': 'allow' if role == 'coordinator' else 'deny'}
        agents[role] = {'mode': 'primary' if role == 'coordinator' else 'subagent',
                        'description': 'Kizuna ' + role, 'model': 'kizuna/' + model.tag,
                        'prompt': PROMPTS[role], 'permission': permission}
    return {'autoupdate': False, 'enabled_providers': ['kizuna'],
            'provider': {'kizuna': {'npm': '@ai-sdk/openai-compatible', 'name': 'Kizuna guarded gateway',
                                    'options': {'baseURL': endpoint, 'apiKey': 'local-no-secret'}, 'models': available}},
            'model': agents['coordinator']['model'], 'agent': agents}


def prepare(executable, directory, base_url, runtime, env, stack):
    config = _config(base_url, *runtime)
    config['default_agent'] = 'coordinator'
    path = directory / CONFIG
    path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
    env = {key: value for key, value in env.items() if not key.startswith('OPENCODE_')}
    for key in ('CONFIG', 'DATA', 'CACHE', 'STATE'):
        env[f'XDG_{key}_HOME'] = str(directory / key.lower())
    env.update(OPENCODE_CONFIG=str(path), OPENCODE_DISABLE_PROJECT_CONFIG='true',
               OPENCODE_DISABLE_MODELS_FETCH='true', OPENCODE_DISABLE_AUTOUPDATE='true',
               OPENCODE_DISABLE_CLAUDE_CODE='true')
    return [executable, '--standalone'], env


def session(argv=None):
    return launch('opencode', prepare, argv)


def directory(destination):
    path = Path(destination)
    if path.is_symlink() or not path.is_dir():
        raise ValueError('destination must be an existing, non-symlink directory')
    return path


def exclusive(path, data):
    fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    except BaseException:
        path.unlink()
        raise


def install(destination, endpoint, dry_run=False, config_file=None, mcp_policy=None):
    path = directory(destination)
    config = generate(endpoint, config_file)
    if mcp_policy is not None:
        from kizuna.integrations.mcp import load_policy
        workspace, _, _ = load_policy(mcp_policy)
        if path.resolve() != workspace:
            raise ValueError('policy workspace must match destination')
        config['mcp'] = {'kizuna': {'type': 'local', 'enabled': True,
                         'command': [sys.executable, '-I', '-m', 'kizuna.integrations.mcp',
                                     '--policy', str(Path(mcp_policy).resolve())]}}
        config['agent']['qa']['permission']['kizuna_kizuna_qa_run'] = 'allow'
        config['agent']['docs']['permission']['kizuna_kizuna_docs_apply'] = 'allow'
        config['agent']['qa']['prompt'] += ' Use kizuna_qa_run only for operator-approved checks.'
        config['agent']['docs']['prompt'] += ' Use kizuna_docs_apply only for operator-approved patches.'
    for name in (CONFIG, 'opencode.jsonc', '.opencode', RECEIPT):
        if os.path.lexists(str(path / name)):
            raise FileExistsError('configuration collision: ' + name)
    data = (json.dumps(config, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
    receipt = (json.dumps({'sha256': hashlib.sha256(data).hexdigest()}) + '\n').encode()
    if dry_run:
        return config
    exclusive(path / CONFIG, data)
    try:
        exclusive(path / RECEIPT, receipt)
    except BaseException:
        # Never remove a file that was changed after creation.
        if not (path / CONFIG).is_symlink() and (path / CONFIG).read_bytes() == data:
            (path / CONFIG).unlink()
        raise
    return config


def uninstall(destination):
    path = directory(destination)
    config, receipt = path / CONFIG, path / RECEIPT
    if config.is_symlink() or receipt.is_symlink() or not config.is_file() or not receipt.is_file():
        raise ValueError('owned regular files are required')
    try:
        info = json.loads(receipt.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise ValueError('invalid ownership receipt') from exc
    if (not isinstance(info, dict) or set(info) != {'sha256'}
            or info['sha256'] != hashlib.sha256(config.read_bytes()).hexdigest()):
        raise ValueError('configuration changed; refusing uninstall')
    config.unlink()
    receipt.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    setup = sub.add_parser('install')
    setup.add_argument('--destination', required=True)
    setup.add_argument('--gateway', required=True)
    setup.add_argument('--config-file', help='canonical runtime config (same file as gateway)')
    setup.add_argument('--mcp-policy', help='opt in to the operator-approved MCP policy')
    setup.add_argument('--dry-run', action='store_true')
    remove = sub.add_parser('uninstall')
    remove.add_argument('--destination', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'install':
            config = install(args.destination, args.gateway, args.dry_run, args.config_file, args.mcp_policy)
            print(json.dumps(config, indent=2) if args.dry_run else 'Installed project-local OpenCode configuration')
        else:
            uninstall(args.destination)
            print('Removed unchanged Kizuna OpenCode configuration')
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, 'kizuna-opencode: %s\n' % exc)


if __name__ == '__main__':
    main()
