#!/usr/bin/env python3
"""Explicit one-shot, local compatible inference; no lifecycle management.

Example config (a separate operator-owned JSON file):
  {"roles":{"coder":{"provider":"openai","endpoint":"http://127.0.0.1:8080/v1",
    "model":"your-model-id","max_context_tokens":4096,"max_output_tokens":256}}}
Run: python3 kizuna_manual.py --config FILE --role coder --accept-manual-residency
Provide a JSON object on stdin: {"messages":[{"role":"user","content":"Hi"}],
"tools":[]}. Messages and optional tools use OpenAI chat format.

The flag attests that the operator manages model residency and configures the
runtime context limit. Generic APIs cannot set or verify context size, count
input tokens reliably, prove model identity, or enforce output limits upstream.
This utility passes max_tokens; it cannot verify that the server honors it.
It does not start, stop, load, unload, or discover models, or execute tools.
"""
import argparse
import http.client
import json
import sys

from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
from kizuna_router.config.commands import _snapshot

LIMIT = 1024 * 1024


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _json(raw):
    return json.loads(raw, object_pairs_hook=_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid JSON constant')))


def run(config_path, role, request, accept_manual_residency=False):
    """Run one request; caller must opt in on every invocation."""
    if accept_manual_residency is not True:
        raise ValueError('explicit manual residency acceptance required')
    raw, _ = _snapshot(config_path)
    config = _json(raw)
    if not isinstance(config, dict) or set(config) != {'roles'} or not isinstance(config['roles'], dict):
        raise ValueError('invalid configuration')
    if not isinstance(role, str) or not role or role not in config['roles']:
        raise ValueError('unknown role')
    entry = config['roles'][role]
    keys = {'provider', 'endpoint', 'model', 'max_context_tokens', 'max_output_tokens'}
    if not isinstance(entry, dict) or set(entry) != keys:
        raise ValueError('invalid role configuration')
    model = entry['model']
    if not isinstance(model, str) or not model.strip() or model != model.strip():
        raise ValueError('invalid model ID')
    context, output = entry['max_context_tokens'], entry['max_output_tokens']
    if type(context) is not int or not 1 <= context <= 1048576:
        raise ValueError('invalid context limit')
    if type(output) is not int or not 1 <= output <= min(context, 32768):
        raise ValueError('invalid output limit')
    if not isinstance(request, dict) or not set(request) <= {'messages', 'tools'} or 'messages' not in request:
        raise ValueError('invalid request fields')
    client = CompatibleClient(entry['provider'], entry['endpoint'])
    message = client.complete(model, request['messages'], tools=request.get('tools'),
                              max_tokens=output, manually_managed=True)
    return {'role': role, 'provider': entry['provider'], 'model': model,
            'message': message, 'residency_verified': False,
            'context_limit_tokens': context, 'context_limit_verified': False,
            'output_limit_tokens': output, 'output_limit_verified': False,
            'warning': 'Residency and limits are unverified; operator must enforce runtime context and lifecycle controls.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument('--config', required=True)
    parser.add_argument('--role', required=True)
    parser.add_argument('--accept-manual-residency', action='store_true', help='attest manual residency and runtime context management for this request')
    args = parser.parse_args(argv)
    try:
        if not args.accept_manual_residency:
            raise ValueError('explicit --accept-manual-residency required')
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError('request too large')
        result = run(args.config, args.role, _json(raw), args.accept_manual_residency)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except http.client.HTTPException:
        print('kizuna_manual: invalid upstream HTTP response', file=sys.stderr)
        return 1
    except (ValueError, OSError, UnicodeError, OverflowError, RecursionError) as exc:
        print('kizuna_manual: %s' % str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
