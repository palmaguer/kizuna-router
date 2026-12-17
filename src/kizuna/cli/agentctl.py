"""Local role routing and model switching commands."""

import argparse
import json
import sys
from pathlib import Path

from kizuna.config.runtime import ROLE_ORDER, load_runtime_settings
from kizuna.files import MAX_INPUT, read_role_prompt, read_text
from kizuna.runtime.backend import Failure
from kizuna.runtime.controller import Controller, STATE
from kizuna.backends import runtime_for
from kizuna.workflows.checks import run_check

DISPATCH = {'architecture': 'architect', 'development': 'developer',
            'documentation': 'docs'}


def approved_handoff(report, action, coordinator_tag):
    if action not in DISPATCH:
        raise Failure(f'{action}: not dispatchable; QA and approval are operator actions')
    if (not isinstance(report, dict) or report.get('role') != 'coordinator' or
            report.get('requested_model') != coordinator_tag or
            report.get('response_model') != coordinator_tag or
            report.get('finish_reason') != 'stop' or not isinstance(report.get('content'), str)):
        raise Failure('expected a completed report from the configured coordinator')
    try:
        proposal = json.loads(report['content'])
    except ValueError as exc:
        raise Failure('invalid coordinator handoff: expected plain JSON') from exc
    text_fields = ('phase', 'next_action', 'task', 'reason')
    if (not isinstance(proposal, dict) or
            any(not isinstance(proposal.get(k), str) or not proposal[k].strip() for k in text_fields) or
            not isinstance(proposal.get('acceptance_criteria'), list) or
            any(not isinstance(k, str) or not k.strip() for k in proposal['acceptance_criteria'])):
        raise Failure('invalid coordinator handoff: missing or malformed fields')
    if proposal['next_action'] != action:
        raise Failure(f'approval does not match the coordinator proposal ({proposal["next_action"]!r})')
    handoff = {key: proposal[key] for key in ('phase', 'task', 'acceptance_criteria')}
    return DISPATCH[action], json.dumps(handoff, ensure_ascii=False, indent=2)


def add_run_options(parser):
    parser.add_argument('--context', type=Path, action='append', default=[], help='explicit UTF-8 context file; repeatable')
    parser.add_argument('--prepare', action='store_true', help='warm/switch atomically before running')
    parser.add_argument('--allow-unload', action='store_true', help='with --prepare; only if external clients are idle')
    parser.add_argument('--no-think', action='store_true', help='explicitly disable thinking for this call')


def main(argv=None):
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--config-file', type=Path, help='override the user runtime configuration')
        subs = parser.add_subparsers(dest='command', required=True)
        status = subs.add_parser('status', help='inspect installed profiles and residents without changing the backend')
        switch = subs.add_parser('switch', help='prepare and verify an explicit profile')
        switch.add_argument('profile', help='configured profile name or role')
        switch.add_argument('--allow-unload', action='store_true', help='only if external clients are idle')
        run = subs.add_parser('run', help='run a role against its pinned model')
        run.add_argument('role', choices=ROLE_ORDER)
        run.add_argument('--input', type=Path, required=True, help='UTF-8 task file or - for stdin')
        add_run_options(run)
        dispatch = subs.add_parser('dispatch', help='route a coordinator handoff with explicit operator approval')
        dispatch.add_argument('report', type=Path, help='JSON output from agentctl run coordinator')
        dispatch.add_argument('--approve', choices=sorted(DISPATCH), required=True)
        add_run_options(dispatch)
        recover = subs.add_parser('recover', help='clear interrupted-operation guards; does not unload anything')
        recover.add_argument('--confirm-idle', required=True, action='store_true')
        qa = subs.add_parser('qa', help='run one operator-approved check without asking a model for commands')
        qa.add_argument('check')
        qa.add_argument('--workspace', type=Path, required=True)
        qa.add_argument('--manifest', type=Path, required=True, help='trusted JSON check manifest')
        for command in (status, switch, run, dispatch, recover):
            command.add_argument('--config-file', type=Path, default=argparse.SUPPRESS,
                                 help='override the user runtime configuration')
        args = parser.parse_args(argv)
        if args.command == 'qa':
            result = run_check(args.workspace.resolve(), args.check, json.loads(read_text(args.manifest)))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            code = result['exit_code']
            return min(255, code if code >= 0 else 128 - code)

        data, (endpoint, models, roles) = load_runtime_settings(args.config_file)
        runtime = runtime_for(data, endpoint)
        if getattr(args, 'no_think', False) and not runtime.supports_think_option:
            raise Failure('--no-think is unavailable for this runtime')
        app = Controller(runtime, STATE, models, roles)
        rc = 0
        if args.command == 'status':
            result = app.status()
        elif args.command == 'recover':
            result = app.recover()
        elif args.command == 'switch':
            profile = args.profile if args.profile in models else roles.get(args.profile)
            if profile is None:
                raise Failure(f'unknown role or profile: {args.profile}')
            result = app.switch(profile, args.allow_unload)
        else:
            if args.allow_unload and not args.prepare:
                parser.error('--allow-unload requires --prepare')
            if args.command == 'dispatch':
                tag = models[roles['coordinator']].tag
                role, task = approved_handoff(json.loads(read_text(args.report)), args.approve, tag)
            else:
                role = args.role
                task = (sys.stdin.buffer.read(MAX_INPUT + 1).decode('utf-8')
                        if str(args.input) == '-' else read_text(args.input))
            prompt = read_role_prompt(role)
            if not task.strip():
                raise Failure('task input is empty')
            for path in args.context:
                task += f'\n\n--- Context file: {path.name} ---\n{read_text(path)}'
                if len(task.encode('utf-8')) > MAX_INPUT:
                    raise Failure('combined task/context exceeds 1 MiB')
            if len(task.encode('utf-8')) > MAX_INPUT:
                raise Failure('task input exceeds 1 MiB')
            result = app.run(role, prompt, task, False if args.no_think else None,
                             args.prepare, args.allow_unload)
            rc = 3 if result['finish_reason'] == 'length' else 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return rc
    except (Failure, OSError, ValueError, TypeError, KeyError) as exc:
        print(f'agentctl: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('agentctl: interrupted; check status before retrying', file=sys.stderr)
        return 130


def model_switch(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == 'status':
        return main(args)
    return main(['switch', *args])


if __name__ == '__main__':
    sys.exit(main())
