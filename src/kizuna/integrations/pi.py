"""Open Pi with the Kizuna runtime configuration and a session-local gateway."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from kizuna.config.runtime import load_runtime_config
from kizuna.http import normalize_origin
from kizuna.integrations.session import launch

RECEIPT = '.kizuna-pi-receipt.json'


def models_config(base_url, models):
    return {'providers': {'kizuna': {
        'baseUrl': base_url,
        'apiKey': 'local',
        'api': 'openai-completions',
        'compat': {
            'supportsStore': False,
            'supportsDeveloperRole': False,
            'supportsReasoningEffort': False,
            'supportsStrictMode': False,
            'maxTokensField': 'max_completion_tokens',
        },
        'models': [
            {'id': model.tag, 'input': ['text'], 'reasoning': False,
             'contextWindow': model.context, 'maxTokens': max(1, min(2048, model.context // 4))}
            for model in models.values()
        ],
    }}}


def prepare(executable, directory, base_url, runtime, env, stack):
    models, roles = runtime
    config = models_config(base_url, models)
    (directory / 'models.json').write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
    coordinator = models[roles['coordinator']].tag
    return [executable, '--agent-dir', str(directory), '--offline', '--no-session',
            '--provider', 'kizuna', '--model', coordinator], env


def session(argv=None):
    return launch('pi', prepare, argv)


def _directory(destination):
    path = Path(destination)
    if not path.is_absolute() or not path.is_dir() or path.is_symlink():
        raise ValueError('destination must be an existing absolute non-symlink directory')
    return path


def _json_bytes(data):
    return (json.dumps(data, indent=2) + '\n').encode('utf-8')


def install(destination, gateway, config_file=None, dry_run=False):
    path = _directory(destination)
    url = urlsplit(gateway)
    origin = normalize_origin(url._replace(path='').geturl())
    if url.path != '/v1' or url.port in (None, 11434):
        raise ValueError('gateway must be a loopback HTTP /v1 URL with an explicit non-Ollama port')
    _, models, roles = load_runtime_config(config_file)
    contents = {
        'models.json': _json_bytes(models_config(origin + '/v1', models)),
        'settings.json': _json_bytes({'defaultProvider': 'kizuna',
                                     'defaultModel': models[roles['coordinator']].tag}),
    }
    receipt = _json_bytes({name: hashlib.sha256(raw).hexdigest() for name, raw in contents.items()})
    files = {**contents, RECEIPT: receipt}
    for name in files:
        if os.path.lexists(path / name):
            raise FileExistsError('configuration collision: ' + name)
    if dry_run:
        return {name: json.loads(raw) for name, raw in contents.items()}
    created = []
    try:
        for name, raw in files.items():
            dest = path / name
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append((dest, raw))
            with os.fdopen(fd, 'wb') as out:
                out.write(raw)
    except BaseException:
        for dest, raw in reversed(created):
            if not dest.is_symlink() and dest.is_file() and dest.read_bytes() == raw:
                dest.unlink()
        raise


def uninstall(destination):
    path = _directory(destination)
    receipt = path / RECEIPT
    if receipt.is_symlink() or not receipt.is_file():
        raise ValueError('missing Pi integration receipt')
    fingerprints = json.loads(receipt.read_bytes())
    if not isinstance(fingerprints, dict) or set(fingerprints) != {'models.json', 'settings.json'}:
        raise ValueError('invalid Pi integration receipt')
    for name, digest in fingerprints.items():
        target = path / name
        if target.is_symlink() or not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError('generated file missing or modified: ' + name)
    for name in fingerprints:
        (path / name).unlink()
    receipt.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage a persistent Pi integration.')
    commands = parser.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('install')
    setup.add_argument('--destination', required=True)
    setup.add_argument('--gateway', required=True)
    setup.add_argument('--config-file', type=Path)
    setup.add_argument('--dry-run', action='store_true')
    remove = commands.add_parser('uninstall')
    remove.add_argument('--destination', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'install':
            data = install(args.destination, args.gateway, args.config_file, args.dry_run)
            print(json.dumps(data, indent=2) if args.dry_run else 'Installed Pi configuration')
        else:
            uninstall(args.destination)
            print('Removed unchanged Pi configuration')
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, f'kizuna {args.command} pi: {exc}\n')
