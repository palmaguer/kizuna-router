#!/usr/bin/env python3
"""Command-line entry point for Kizuna."""
import os
import sys
from importlib import import_module

HELP = '''Kizuna — local model orchestration

Usage:
  kizuna connect [options]             Discover and assign local models and a fallback
  kizuna refresh [--config PATH]       Refresh model availability and report fallback use
  kizuna init [setup options]           Create a new runtime config (never overwrite)
  kizuna models [discovery options]     Discover model IDs; capabilities are unknown
  kizuna config show|set-role [options] Inspect or update an existing runtime config
  kizuna status [options]              Inspect configured and resident models
  kizuna switch PROFILE [options]      Prepare a model by profile or role
  kizuna run ROLE [options]            Run a task against the model assigned to a role
  kizuna dispatch REPORT [options]     Execute an approved coordinator handoff
  kizuna qa CHECK [options]            Run a named check from a trusted manifest
  kizuna recover --confirm-idle        Clear interrupted-operation guards
  kizuna gateway [options]             Start the loopback model gateway
  kizuna opencode|codex|claude|pi         Start a local gateway in selected agent
  kizuna install opencode|codex|claude|pi [options]
  kizuna uninstall opencode|codex|claude|pi [options]

Run any command with --help for its exact options. Configuration and installer
commands require absolute config and destination paths. The gateway supports
--allow-unload for managed model switching. Agent launchers enable managed
switching for their sessions. OpenCode installs project-local files. Codex installs
an isolated client home and requires the pinned catalog.
Remote discovery/configuration requires the underlying explicit --allow-remote.
'''
PATH_OPTIONS = {'--config', '--config-file', '--destination', '--mcp-policy', '--template-catalog'}
RUNTIME_COMMANDS = {'status', 'switch', 'run', 'dispatch', 'qa', 'recover'}
CLIENTS = ('opencode', 'codex', 'claude', 'pi')


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args == ['--help'] or args == ['-h']:
        print(HELP, end='')
        return 0
    command = args.pop(0)
    if command in RUNTIME_COMMANDS:
        return import_module('kizuna.cli.agentctl').main([command, *args], prog='kizuna')
    if command == 'gateway':
        return import_module('kizuna.gateway.server').main(args, prog='kizuna gateway')
    prefix = []
    if command in ('init', 'models'):
        module = 'kizuna.config.commands'
        prefix = ['setup' if command == 'init' else 'discover']
    elif command in ('connect', 'refresh'):
        module = 'kizuna.config.commands'
        prefix = [command]
    elif command in CLIENTS:
        module = 'kizuna.integrations.' + command
    elif command == 'config':
        module = 'kizuna.config.commands'
        if not args or args[0] in ('-h', '--help'):
            print('Usage: kizuna config show|set-role [options]\nUse kizuna config show --help or kizuna config set-role --help.')
            return 0
        if args[0] not in ('show', 'set-role'):
            print('Expected config show or set-role', file=sys.stderr)
            return 2
    elif command in ('install', 'uninstall'):
        if not args or args[0] in ('-h', '--help'):
            print('Usage: kizuna %s %s [options]\nUse kizuna %s CLIENT --help for options.' %
                  (command, '|'.join(CLIENTS), command))
            return 0
        client = args.pop(0)
        if client not in CLIENTS:
            print('Unsupported client: %s. Generic APIs are manual only.' % client, file=sys.stderr)
            return 2
        module = 'kizuna.integrations.' + client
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
    integration = import_module(module)
    if command in CLIENTS:
        return integration.session(args)
    return integration.main([*prefix, *args])


if __name__ == '__main__':
    sys.exit(main())
