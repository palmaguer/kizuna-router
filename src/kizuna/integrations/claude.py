#!/usr/bin/env python3
"""Generate Claude Code native agent definitions from canonical local config.

This only emits data: it does not start a bridge or invoke Claude Code.
"""
import argparse
import ipaddress
import json
import hashlib

from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from kizuna.config.runtime import load_runtime_config


def generate(config_file, bridge):
    try:
        parts = urlsplit(bridge)
        address = ipaddress.ip_address(parts.hostname)
        valid = (parts.scheme == 'http' and address.version == 4 and address.is_loopback
                 and parts.port not in (None, 0, 11434) and not parts.path
                 and not parts.query and not parts.fragment
                 and parts.username is None and parts.password is None)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError('bridge must be a numeric IPv4 loopback HTTP origin with an explicit non-Ollama port')
    _, models, roles = load_runtime_config(config_file)
    agents = {}
    for role in ('architect', 'developer', 'qa', 'docs'):
        instruction = ('Implement only authorized changes; request approval. Preserve unrelated changes.'
                       if role == 'developer' else 'Inspect and report; do not edit files or execute commands.')
        agents[role] = {'description': 'Kizuna ' + role, 'prompt': instruction,
                        'model': models[roles[role]].tag,
                        'tools': ['Read', 'Edit'] if role == 'developer' else ['Read']}
    return {'bridge': bridge, 'model': models[roles['coordinator']].tag, 'agents': agents}


def install(config_file, bridge, destination, dry_run=False):
    dest = Path(destination)
    if not dest.is_absolute() or dest.is_symlink() or not dest.is_dir():
        raise ValueError('destination must be an existing absolute non-symlink directory')
    if dest.resolve() in (Path.home().resolve(), (Path.home() / '.claude').resolve()) or dest.name == '.claude':
        raise ValueError('destination must not be a Claude configuration directory')
    if any(dest.iterdir()):
        raise ValueError('destination must be empty')
    data = generate(config_file, bridge)
    _, models, roles = load_runtime_config(config_file)
    data['context'] = min(models[roles[role]].context for role in roles)
    payload = (json.dumps(data, sort_keys=True, indent=2) + '\n').encode()
    receipt = (json.dumps({'version': 1, 'sha256': hashlib.sha256(payload).hexdigest()}, sort_keys=True) + '\n').encode()
    if not dry_run:
        try:
            for name, content in (('adapter.json', payload), ('receipt.json', receipt)):
                with (dest / name).open('xb') as out:
                    out.write(content)
        except OSError:
            # Never remove a file on an unsuccessful install: it may belong to another process.
            raise
    return data


def _installed(destination):
    dest = Path(destination)
    if not dest.is_absolute() or dest.is_symlink() or not dest.is_dir():
        raise ValueError('invalid installation directory')
    files = [dest / 'adapter.json', dest / 'receipt.json']
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('installation is missing or contains symlinks')
    raw = files[0].read_bytes()
    expected = (json.dumps({'version': 1, 'sha256': hashlib.sha256(raw).hexdigest()}, sort_keys=True) + '\n').encode()
    if files[1].read_bytes() != expected:
        raise ValueError('installation changed; refusing operation')
    data = json.loads(raw)
    # Revalidate the saved origin even if the receipt was edited.
    parts = urlsplit(data['bridge'])
    if (parts.scheme != 'http' or not parts.hostname or
            not ipaddress.ip_address(parts.hostname).is_loopback or
            ipaddress.ip_address(parts.hostname).version != 4 or
            parts.port in (None, 0, 11434) or parts.path or parts.query or
            parts.fragment or parts.username is not None or parts.password is not None):
        raise ValueError('invalid saved bridge')
    return data


def uninstall(destination):
    _installed(destination)
    dest = Path(destination)
    for name in ('adapter.json', 'receipt.json'):
        (dest / name).unlink()


def run(destination, workspace, executable, prompt, no_cache=False):
    if not no_cache:
        raise ValueError('explicit --claude-code-no-cache acknowledgement required')
    data = _installed(destination)
    workspace = Path(workspace)
    executable = Path(executable)
    if not workspace.is_absolute() or not workspace.is_dir() or not executable.is_absolute() or not executable.is_file():
        raise ValueError('workspace and Claude executable must be absolute existing paths')
    sandbox = Path('/usr/bin/sandbox-exec')
    if sys.platform != 'darwin' or not sandbox.is_file():
        raise ValueError('macOS sandbox-exec is required to block cloud access')
    port = urlsplit(data['bridge']).port
    # Restrict every subprocess to the selected bridge port; local identity is not authenticated.
    profile = '(version 1) (allow default) (deny network-outbound) (deny mach-lookup (global-name "com.apple.securityd")) (allow network-outbound (remote tcp "localhost:%d"))' % port
    with tempfile.TemporaryDirectory(prefix='kizuna-claude-home-') as home:
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': home, 'TMPDIR': home,
               'ANTHROPIC_BASE_URL': data['bridge'], 'ANTHROPIC_API_KEY': 'local-not-a-credential',
               'MAX_THINKING_TOKENS': '0', 'CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS': '1',
               'CLAUDE_CODE_EFFORT_LEVEL': 'auto', 'CLAUDE_CODE_MAX_CONTEXT_TOKENS': str(data['context']),
               'DISABLE_TELEMETRY': '1', 'DISABLE_ERROR_REPORTING': '1',
               'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'NO_PROXY': '127.0.0.1,localhost,::1',
               'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1', 'ALL_PROXY': 'http://127.0.0.1:1'}
        tools = 'Agent,Read'
        allowed = 'Read'
        cmd = [str(sandbox), '-p', profile, str(executable), '--restricted', '--strict-mcp-config',
               '--tools', tools, '--allowedTools', allowed, '--permission-mode', 'dontAsk',
               '--no-session-persistence', '--model', data['model'], '--agents', json.dumps(data['agents']),
               '--max-turns', '10', '-p', prompt]
        print('Warning: experimental bridge; no prompt cache; token usage is synthetic. Sandbox restricts network, not filesystem.', file=sys.stderr, flush=True)
        return subprocess.run(cmd, cwd=str(workspace), env=env).returncode


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ('install', 'uninstall', 'run'):
        parser = argparse.ArgumentParser(description=__doc__)
        sub = parser.add_subparsers(dest='action', required=True)
        ins = sub.add_parser('install')
        ins.add_argument('--config-file', help='override the user runtime configuration')
        ins.add_argument('--bridge', required=True)
        ins.add_argument('--destination', required=True)
        ins.add_argument('--dry-run', action='store_true')
        remove = sub.add_parser('uninstall')
        remove.add_argument('--destination', required=True)
        launch = sub.add_parser('run')
        launch.add_argument('--destination', required=True)
        launch.add_argument('--workspace', required=True)
        launch.add_argument('--claude', required=True)
        launch.add_argument('--prompt', required=True)
        launch.add_argument('--claude-code-no-cache', action='store_true')
        args = parser.parse_args(argv)
        try:
            if args.action == 'install':
                print(json.dumps(install(args.config_file, args.bridge, args.destination, args.dry_run), indent=2))
            elif args.action == 'uninstall':
                uninstall(args.destination)
            else:
                raise SystemExit(run(args.destination, args.workspace, args.claude, args.prompt, args.claude_code_no_cache))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            parser.exit(1, 'kizuna-claude: %s\n' % exc)
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-file', help='override the user runtime configuration')
    parser.add_argument('--bridge', required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(generate(args.config_file, args.bridge), indent=2))
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, 'kizuna-claude: %s\n' % exc)


if __name__ == '__main__':
    main()
