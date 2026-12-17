#!/usr/bin/env python3
"""Explicit, opt-in facade for Kizuna's existing configuration tools."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
HELP = '''Kizuna — explicit, opt-in local configuration

Usage:
  kizuna connect [options]             Discover and assign local models and a fallback
  kizuna refresh --config PATH         Refresh model availability and report fallback use
  kizuna init [setup options]           Create a new runtime config (never overwrite)
  kizuna models [discovery options]     Discover model IDs; capabilities are unknown
  kizuna config show|set-role [options] Inspect or update an existing runtime config
  kizuna install opencode|codex|claude [options]
  kizuna uninstall opencode|codex|claude [options]

Run any command with --help for its exact options. All file and destination
paths must be absolute. OpenCode installs project-local files; Codex installs
an isolated client home and requires the pinned catalog. These commands do not
start services or load models. Claude Code's launcher is read-only; generic
OpenAI/Anthropic APIs have no native client installer.
Remote discovery/configuration requires the underlying explicit --allow-remote.
'''
PATH_OPTIONS = {'--config', '--config-file', '--destination', '--mcp-policy', '--template-catalog'}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args == ['--help'] or args == ['-h']:
        print(HELP, end='')
        return 0
    command = args.pop(0)
    prefix = []
    if command in ('init', 'models'):
        script = 'kizuna_config.py'
        prefix = ['setup' if command == 'init' else 'discover']
    elif command in ('connect', 'refresh'):
        script = 'kizuna_config.py'
        prefix = [command]
    elif command == 'config':
        script = 'kizuna_config.py'
        if not args or args[0] in ('-h', '--help'):
            print('Usage: kizuna config show|set-role [options]\nUse kizuna config show --help or kizuna config set-role --help.')
            return 0
        if args[0] not in ('show', 'set-role'):
            print('Expected config show or set-role', file=sys.stderr)
            return 2
    elif command in ('install', 'uninstall'):
        if not args or args[0] in ('-h', '--help'):
            print('Usage: kizuna %s opencode|codex|claude [options]\nUse kizuna %s CLIENT --help for options.' % (command, command))
            return 0
        client = args.pop(0)
        if client not in ('opencode', 'codex', 'claude'):
            print('Unsupported client: %s. Generic APIs are manual only.' % client, file=sys.stderr)
            return 2
        script = 'kizuna_' + client + '.py'
        prefix = [command]
    else:
        print('Unknown command: %s\nUse kizuna --help.' % command, file=sys.stderr)
        return 2
    # Check every occurrence, including --option=value; do not normalize supplied paths.
    for i, token in enumerate(args):
        option, separator, value = token.partition('=')
        if option.startswith('--') and option not in PATH_OPTIONS and any(p.startswith(option) for p in PATH_OPTIONS):
            print('Use the full path option, not %s' % option, file=sys.stderr)
            return 2
        if option in PATH_OPTIONS:
            if not separator:
                value = args[i + 1] if i + 1 < len(args) else ''
            if not value or not os.path.isabs(value):
                print('%s requires an explicit absolute path' % option, file=sys.stderr)
                return 2
    try:
        return subprocess.run([sys.executable, str(ROOT / script), *prefix, *args]).returncode
    except OSError as exc:
        print('Unable to run Kizuna tool: %s' % exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
