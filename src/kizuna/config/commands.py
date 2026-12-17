#!/usr/bin/env python3
"""Local provider configuration. This tool never executes model requests."""
import argparse
import json
import os
import sys
import http.client
import ipaddress
from urllib.parse import urlsplit
import hashlib
import stat
import tempfile
from pathlib import Path

from kizuna.config.runtime import (
    ROLE_ORDER, default_runtime_path, parse_runtime_config, valid_model_tag,
)
from kizuna.backends import BACKENDS
from kizuna.runtime.backend import Failure
from kizuna.http import normalize_origin

DISCOVERY_PROVIDERS = (*BACKENDS, 'openai', 'anthropic')

def _validate_snapshot(raw):
    return parse_runtime_config(raw.decode('utf-8'))[0]


def _snapshot(path):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid() or before.st_nlink != 1:
            raise ValueError('Configuration must be an owned regular file with one link')
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise ValueError('Configuration must not be a symlink')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(1024 * 1024 + 1)
        after = os.fstat(fd)
        if len(raw) > 1024 * 1024 or _identity(before) != _identity(after):
            raise ValueError('Configuration is too large or changed while reading')
        return raw, after
    finally:
        os.close(fd)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _replace_snapshot(path, raw, info, replacement):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix='.kizuna-config-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            if os.fstat(stream.fileno()).st_gid != info.st_gid:
                os.fchown(stream.fileno(), -1, info.st_gid)
            os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
            stream.write(replacement)
            stream.flush()
            os.fsync(stream.fileno())
        current, current_info = _snapshot(path)
        if _identity(current_info) != _identity(info) or hashlib.sha256(current).digest() != hashlib.sha256(raw).digest():
            raise ValueError('Configuration changed since it was read')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def config_command(args):
    path = args.config if args.config is not None else default_runtime_path()
    raw, info = _snapshot(path)
    data = _validate_snapshot(raw)
    if args.command == 'show':
        summary = {'roles': data['roles'], 'profiles': {
            name: entry['model'] for name, entry in data['providers'].items()}}
        if 'connection' in data:
            summary['connection'] = data['connection']
        print(json.dumps(summary, indent=2))
        return
    role, profile = args.role, args.profile
    if args.interactive:
        role = input('Role (coordinator/architect/developer/qa/docs): ').strip()
        profile = input('Existing profile: ').strip()
    if role not in data['roles'] or profile not in data['providers']:
        raise ValueError('Select an existing role and profile explicitly')
    previous = data['roles'][role]
    data['roles'][role] = profile
    replacement = (json.dumps(data, indent=2) + '\n').encode('utf-8')
    _validate_snapshot(replacement)
    if not args.dry_run and previous != profile:
        _replace_snapshot(path, raw, info, replacement)
    print(json.dumps({'role': role, 'from_profile': previous, 'to_profile': profile,
                      'changed': previous != profile, 'dry_run': args.dry_run}))


def endpoint_parts(endpoint, allow_remote=False):
    parts = urlsplit(endpoint)
    port = parts.port  # Access validates the URL port before configuration is saved.
    if port == 0:
        raise ValueError('Endpoint port must be between 1 and 65535')
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError('Endpoint must be an HTTP(S) URL without credentials, query or fragment')
    host = parts.hostname
    if host == 'localhost':
        host = '127.0.0.1'
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local and not allow_remote:
        raise ValueError('Non-loopback endpoint requires --allow-remote')
    return parts, host


def discover(provider, endpoint, allow_remote):
    if provider == 'lmstudio':
        models = BACKENDS[provider](normalize_origin(endpoint)).tags()
        return {'models': list(models), 'api_identity': 'unverified', 'capabilities': 'unknown'}
    parts, host = endpoint_parts(endpoint, allow_remote)
    suffix = {'ollama': '/api/tags', 'openai': '/models', 'anthropic': '/models'}[provider]
    path = parts.path.rstrip('/') + suffix
    conn_class = http.client.HTTPSConnection if parts.scheme == 'https' else http.client.HTTPConnection
    conn = conn_class(host, parts.port, timeout=3)
    try:
        headers = {'Accept': 'application/json'}
        if provider == 'anthropic':
            headers['anthropic-version'] = '2023-06-01'
        conn.request('GET', path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('Model discovery returned HTTP %d; capabilities unknown' % response.status)
        payload = response.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024:
            raise ValueError('Discovery response too large')
        data = json.loads(payload)
        key, field = ('models', 'name') if provider == 'ollama' else ('data', 'id')
        items = data[key]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError('Unexpected model list; capabilities unknown')
        model_ids = [item.get('model', item.get(field)) if provider == 'ollama' else item.get(field)
                     for item in items]
        if any(not isinstance(model, str) or not model for model in model_ids):
            raise ValueError('Unexpected model list; capabilities unknown')
        return {'models': model_ids, 'api_identity': 'unverified', 'capabilities': 'unknown'}
    finally:
        conn.close()


def write_new_config(path, config):
    data = (json.dumps(config, indent=2) + '\n').encode('utf-8')
    # Publish a complete file without replacing an existing profile.
    directory = Path(path).absolute().parent
    with tempfile.NamedTemporaryFile(prefix='.kizuna-config-', dir=directory) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)


def connect(args):
    name, endpoint = args.name, args.endpoint
    provider = args.provider
    if args.interactive:
        if args.assign or args.fallback:
            raise ValueError('Use interactive prompts or --assign and --fallback')
        while provider is None:
            selection = input('Backend (Ollama/LM Studio) [Ollama]: ').strip()
            selection = selection.casefold().replace(' ', '') or 'ollama'
            if selection in BACKENDS:
                provider = selection
            else:
                print('Choose Ollama or LM Studio.', file=sys.stderr)
        name = name or input('Connection name: ').strip()
        label = 'LM Studio' if provider == 'lmstudio' else 'Ollama'
        endpoint = endpoint or input(f'{label} endpoint URL: ').strip()
    provider = provider or 'ollama'
    if not name or not name.strip() or not endpoint:
        raise ValueError('Provide a connection name and endpoint')
    endpoint = normalize_origin(endpoint)
    available = sorted(set(discover(provider, endpoint, False)['models']))
    available = [tag for tag in available if valid_model_tag(tag)]
    if not available:
        raise ValueError('No eligible local models were discovered')
    if args.interactive:
        for number, model in enumerate(available, 1):
            print('%d. %s' % (number, model))

        def choose(label):
            while True:
                selection = input(label + ' (number or model ID): ').strip()
                if selection in available:
                    return selection
                if selection.isascii() and selection.isdecimal() and len(selection) <= len(str(len(available))):
                    index = int(selection)
                    if 1 <= index <= len(available):
                        return available[index - 1]
                print('Choose a listed model.', file=sys.stderr)

        roles = {role: choose(role) for role in ROLE_ORDER}
        fallback = choose('General fallback')
    else:
        roles = {}
        for assignment in args.assign:
            role, separator, model = assignment.partition('=')
            if not separator or role not in ROLE_ORDER or role in roles:
                raise ValueError('Use one --assign ROLE=MODEL per role')
            roles[role] = model
        if set(roles) != set(ROLE_ORDER) or not args.fallback:
            raise ValueError('Provide all five role assignments and --fallback')
        fallback = args.fallback
    selected = set(roles.values()) | {fallback}
    if selected - set(available):
        raise ValueError('Selected models were not listed: ' + ', '.join(sorted(selected - set(available))))
    providers = {tag: {'type': provider, 'endpoint': endpoint, 'model': tag,
                       'weight': 'light' if tag == roles['coordinator'] else 'heavy',
                       'context': args.context, 'listed': True}
                 for tag in sorted(selected)}
    config = {'connection': {'name': name.strip(), 'fallback': fallback},
              'providers': providers, 'roles': roles}
    _validate_snapshot(json.dumps(config).encode('utf-8'))
    if not args.dry_run:
        path = args.config
        if path is None:
            path = default_runtime_path()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_new_config(path, config)
    print(json.dumps(config, indent=2))


def refresh(path):
    raw, _ = _snapshot(path)
    data, (endpoint, models, roles) = parse_runtime_config(raw.decode('utf-8'))
    connection = data.get('connection')
    if connection is None:
        raise ValueError('Refresh requires a named connection created by kizuna connect')
    provider = next(iter(data['providers'].values()))['type']
    available = set(discover(provider, endpoint, False)['models'])
    fallback = models[connection['fallback']].tag
    fallback_available = fallback in available
    assignments = {}
    for role, profile in roles.items():
        tag = models[profile].tag
        present = tag in available
        effective = tag if present else fallback if fallback_available else None
        assignments[role] = {'model': tag, 'available': present, 'effective': effective}
        if not present:
            outcome = 'will use fallback %r' % fallback if fallback_available else 'request will stop'
            print('%s: %r is unavailable; %s' % (role, tag, outcome), file=sys.stderr)
    if not fallback_available:
        print('General fallback %r is unavailable' % fallback, file=sys.stderr)
    print(json.dumps({'connection': connection['name'], 'endpoint': endpoint,
                      'models': sorted(available), 'roles': assignments,
                      'fallback': {'model': fallback, 'available': fallback_available}}, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    connection = commands.add_parser('connect', help='Create a named connection to a local runtime')
    config_help = 'runtime JSON file (default: ~/.config/kizuna/runtime.json or under XDG_CONFIG_HOME)'
    connection.add_argument('--config', type=Path, help=config_help)
    connection.add_argument('--name')
    connection.add_argument('--provider', choices=BACKENDS,
                            help='select the backend (prompt in interactive mode, Ollama otherwise)')
    connection.add_argument('--endpoint')
    connection.add_argument('--interactive', action='store_true')
    connection.add_argument('--assign', action='append', default=[], metavar='ROLE=MODEL')
    connection.add_argument('--fallback')
    connection.add_argument('--context', type=int, default=4096, help='Context per model (default: 4096)')
    connection.add_argument('--dry-run', action='store_true')
    refresh_command = commands.add_parser('refresh', help='Query the current inventory of a named connection')
    refresh_command.add_argument('--config', type=Path, help=config_help)
    setup = commands.add_parser('setup')
    setup.add_argument('--config', required=True)
    setup.add_argument('--provider', choices=DISCOVERY_PROVIDERS)
    setup.add_argument('--endpoint')
    setup.add_argument('--model')
    setup.add_argument('--weight', choices=['light', 'heavy'])
    setup.add_argument('--context', type=int, help='Explicit context length in tokens')
    setup.add_argument('--role', choices=['coordinator', 'architect', 'developer', 'qa', 'docs'], action='append')
    setup.add_argument('--interactive', action='store_true', help='Prompt for one or more provider/model assignments')
    setup.add_argument('--entry', action='append', default=[], help='Additional JSON object with type, endpoint, model, weight, roles')
    setup.add_argument('--allow-remote', action='store_true')
    setup.add_argument('--dry-run', action='store_true', help='Print config without writing')
    discovery = commands.add_parser('discover')
    discovery.add_argument('--provider', choices=DISCOVERY_PROVIDERS, required=True)
    discovery.add_argument('--endpoint', required=True)
    discovery.add_argument('--allow-remote', action='store_true')
    show = commands.add_parser('show', help='Show runtime role assignments and profiles')
    show.add_argument('--config', type=Path, help=config_help)
    assign = commands.add_parser('set-role', help='Assign a role to an existing profile')
    assign.add_argument('--config', type=Path, help=config_help)
    assign.add_argument('--role', choices=['coordinator', 'architect', 'developer', 'qa', 'docs'])
    assign.add_argument('--profile')
    assign.add_argument('--interactive', action='store_true')
    assign.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if args.command in ('connect', 'refresh'):
        try:
            if args.command == 'connect':
                connect(args)
            else:
                refresh(args.config if args.config is not None else default_runtime_path())
            return
        except (Failure, ValueError, OSError, EOFError, KeyError, TypeError, http.client.HTTPException) as exc:
            parser.exit(1, '%s failed: %s\n' % (args.command, exc))
    if args.command in ('show', 'set-role'):
        if args.command == 'set-role' and ((args.interactive and (args.role or args.profile)) or
                                            (not args.interactive and (not args.role or not args.profile))):
            parser.error('Provide --role and --profile, or use --interactive')
        try:
            config_command(args)
            return
        except FileNotFoundError:
            path = args.config if args.config is not None else default_runtime_path()
            parser.exit(1, f'{path} was not found. Run kizuna connect --interactive.\n')
        except (ValueError, TypeError, OSError, EOFError, UnicodeError):
            parser.exit(1, 'Invalid, unsafe, or changed configuration; no update made\n')
    if args.command == 'discover':
        try:
            print(json.dumps(discover(args.provider, args.endpoint, args.allow_remote)))
            return
        except (Failure, ValueError, OSError, KeyError, TypeError, http.client.HTTPException) as exc:
            parser.exit(1, 'Discovery failed: %s\n' % exc)
    try:
        entries = []
        discovered = {}
        if args.interactive:
            if any([args.provider, args.endpoint, args.model, args.weight, args.role, args.entry, args.context]):
                raise ValueError('Interactive mode cannot be combined with provider options')
            while True:
                provider = input('Provider (ollama/lmstudio/openai/anthropic): ').strip()
                endpoint = input('Endpoint URL: ').strip()
                models = []
                try:
                    if provider not in DISCOVERY_PROVIDERS:
                        raise ValueError('Invalid provider')
                    models = discover(provider, endpoint, args.allow_remote)['models']
                    for number, model in enumerate(models, 1):
                        print('%d. %s' % (number, model))
                except (Failure, ValueError, OSError, KeyError, TypeError, http.client.HTTPException) as exc:
                    print('Discovery unavailable: %s; manual ID is unverified' % exc)
                selected = input('Model number or manual ID: ').strip()
                if selected.isdecimal() and 1 <= int(selected) <= len(models):
                    selected = models[int(selected) - 1]
                discovered[len(entries)] = selected in models
                entries.append({'type': provider,
                                'endpoint': endpoint,
                                'model': selected,
                                'weight': input('Weight (light/heavy): ').strip(),
                                'context': int(input('Context length in tokens: ').strip()),
                                'roles': [r.strip() for r in input('Roles (comma-separated): ').split(',')]})
                if input('Add another model? (y/N): ').strip().lower() != 'y':
                    break
        else:
            if any([args.provider, args.endpoint, args.model, args.weight, args.role]):
                entries.append({'type': args.provider, 'endpoint': args.endpoint, 'model': args.model,
                                'weight': args.weight, 'roles': args.role, 'context': args.context})
            entries.extend(json.loads(e) for e in args.entry)
        if not entries:
            raise ValueError('Provide a model assignment or use --interactive')
        config = {'providers': {}, 'roles': {}}
        for index, entry in enumerate(entries):
            if (not isinstance(entry, dict) or not {'type', 'endpoint', 'model', 'weight', 'roles'} <= set(entry)
                    or set(entry) - {'type', 'endpoint', 'model', 'weight', 'roles', 'context'}):
                raise ValueError('Each entry needs type, endpoint, model, weight, roles')
            context = entry.get('context')
            if context is not None and (type(context) is not int or context <= 0):
                raise ValueError('Context must be a positive integer')
            if entry['type'] not in DISCOVERY_PROVIDERS or entry['weight'] not in ('light', 'heavy'):
                raise ValueError('Invalid provider or weight')
            if not isinstance(entry['endpoint'], str) or not isinstance(entry['model'], str) or not entry['model'].strip():
                raise ValueError('Endpoint and model must be nonempty strings')
            endpoint_parts(entry['endpoint'], args.allow_remote)
            roles = entry['roles']
            if not isinstance(roles, list) or not roles or any(r not in ('coordinator', 'architect', 'developer', 'qa', 'docs') for r in roles):
                raise ValueError('Invalid roles')
            if len(set(roles)) != len(roles) or any(r in config['roles'] for r in roles):
                raise ValueError('A role may only be assigned once')
            name = 'default' if index == 0 else 'provider%d' % (index + 1)
            config['providers'][name] = {'type': entry['type'], 'endpoint': entry['endpoint'],
                'model': entry['model'], 'weight': entry['weight'], 'verified': False,
                'listed': discovered.get(index, False), 'remote_opt_in': args.allow_remote,
                'context': context}
            config['roles'].update({role: name for role in roles})
        if args.dry_run:
            print(json.dumps(config, indent=2))
            return
        fd = os.open(args.config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(config, stream, indent=2)
            stream.write('\n')
    except (ValueError, TypeError, OSError, EOFError) as exc:
        parser.exit(1, 'Invalid configuration: %s\n' % exc)

if __name__ == '__main__':
    main()
