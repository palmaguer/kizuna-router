#!/usr/bin/env python3
"""Operator-approved MCP stdio bridge. See OPENCODE_ADAPTER.md."""
import argparse
import contextlib
import io
import json
import math
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from kizuna_router.runtime.controller import Failure
from kizuna_router.workflows import operator, qa_sandbox


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key: ' + key)
        result[key] = value
    return result


def read_json(path):
    with path.open('rb') as file:
        data = file.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError('JSON file exceeds 1 MiB')
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=unique,
                          parse_constant=lambda x: (_ for _ in ()).throw(ValueError('invalid constant')))
    except RecursionError as exc:
        raise ValueError('JSON nesting too deep') from exc


def absolute_file(value, label):
    if not isinstance(value, str):
        raise ValueError(label + ' must be an absolute file')
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError(label + ' must be an absolute regular file')
    return path.resolve()


class Patch:
    def __init__(self, text):
        self.text = text

    def read_text(self, encoding):
        return self.text


def load_policy(filename):
    policy_path = absolute_file(filename, 'policy')
    policy = read_json(policy_path)
    if not isinstance(policy, dict) or set(policy) != {'workspace', 'manifest', 'checks', 'patches'}:
        raise ValueError('invalid policy keys')
    value = policy['workspace']
    if not isinstance(value, str) or not Path(value).is_absolute() or Path(value).is_symlink() or not Path(value).is_dir():
        raise ValueError('workspace must be an absolute non-symlink directory')
    workspace = Path(value).resolve()
    manifest_path = absolute_file(policy['manifest'], 'manifest')
    if policy_path.is_relative_to(workspace) or manifest_path.is_relative_to(workspace):
        raise ValueError('policy and manifest must be outside workspace')
    manifest = read_json(manifest_path)
    checks = policy['checks']
    if not isinstance(checks, list) or not checks or any(not isinstance(x, str) or not x for x in checks) or len(set(checks)) != len(checks):
        raise ValueError('checks must be a nonempty unique list')
    if not isinstance(manifest, dict):
        raise ValueError('invalid manifest')
    selected = {}
    for name in checks:
        entry = manifest.get(name)
        if not isinstance(entry, dict) or set(entry) != {'argv', 'timeout'}:
            raise ValueError('invalid approved check: ' + name)
        argv, timeout = entry['argv'], entry['timeout']
        if (not isinstance(argv, list) or not argv or any(not isinstance(x, str) or '\x00' in x for x in argv) or not argv[0] or not Path(argv[0]).is_absolute()
                or type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3600):
            raise ValueError('invalid approved check: ' + name)
        selected[name] = entry
    patches = policy['patches']
    if not isinstance(patches, dict) or not patches:
        raise ValueError('patches must be a nonempty object')
    for key, patch in patches.items():
        if (not isinstance(key, str) or not key or not isinstance(patch, dict)
                or set(patch) != {'path', 'preimage_sha256', 'diff'}
                or any(not isinstance(patch[k], str) for k in patch)
                or not re.fullmatch('[0-9a-f]{64}', patch['preimage_sha256'])):
            raise ValueError('invalid patch')
        with contextlib.redirect_stdout(io.StringIO()):
            operator.docs(SimpleNamespace(workspace=workspace, approve=patch['path'],
                preimage_sha256=patch['preimage_sha256'], patch=Patch(patch['diff']), apply=False))
    return workspace, selected, patches


def tool(name, field, description):
    return {'name': name, 'description': description, 'inputSchema': {'type': 'object',
            'properties': {field: {'type': 'string'}}, 'required': [field], 'additionalProperties': False}}


TOOLS = [tool('kizuna_qa_run', 'check', 'Run an operator-approved check in the macOS QA sandbox.'),
         tool('kizuna_docs_apply', 'patch_id', 'Apply an exact operator-approved Markdown patch.')]


def call_tool(params, workspace, checks, patches):
    if (not isinstance(params, dict) or not {'name', 'arguments'} <= set(params)
            or set(params) - {'name', 'arguments', '_meta'}
            or ('_meta' in params and not isinstance(params['_meta'], dict))):
        raise ValueError('invalid tool call')
    name, args = params['name'], params['arguments']
    if name == 'kizuna_qa_run':
        if not isinstance(args, dict) or set(args) != {'check'} or not isinstance(args['check'], str) or args['check'] not in checks:
            raise ValueError('check is not approved')
        check = args['check']
        entry = checks[check]
        run = qa_sandbox.run_approved({check: entry['argv']}, check, workspace, entry['timeout'], bounded=True)
        result = {'check': check, 'argv': entry['argv'], 'workspace': str(workspace),
                  'exit_code': run.returncode, 'ok': run.returncode == 0,
                  'timed_out': run.timed_out, 'stdout': run.stdout, 'stderr': run.stderr,
                  'stdout_truncated': run.stdout_truncated, 'stderr_truncated': run.stderr_truncated}
        return {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': not result['ok']}
    if name == 'kizuna_docs_apply':
        if not isinstance(args, dict) or set(args) != {'patch_id'} or not isinstance(args['patch_id'], str) or args['patch_id'] not in patches:
            raise ValueError('patch is not approved')
        patch = patches[args['patch_id']]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            operator.docs(SimpleNamespace(workspace=workspace, approve=patch['path'],
                preimage_sha256=patch['preimage_sha256'], patch=Patch(patch['diff']), apply=True))
        return {'content': [{'type': 'text', 'text': out.getvalue()}], 'isError': False}
    raise ValueError('unknown tool')


MAX_JSON_BYTES = 1024 * 1024


def input_lines(stream):
    while True:
        line = stream.readline(MAX_JSON_BYTES + 1)
        if not line:
            return
        if len(line) > MAX_JSON_BYTES:
            while line and not line.endswith(b'\n'):
                line = stream.readline(65536)
            yield None
        else:
            yield line


def serve(workspace, checks, patches):
    initialized = False
    for line in input_lines(sys.stdin.buffer):
        request = None
        try:
            if line is None:
                raise ValueError('line too large')
            request = json.loads(line, object_pairs_hook=unique, parse_constant=lambda x: (_ for _ in ()).throw(ValueError('invalid constant')))
        except (ValueError, UnicodeError, RecursionError):
            print(json.dumps({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}), flush=True)
            continue
        try:
            if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
                raise ValueError('invalid request')
            method = request['method']
            if 'id' not in request:
                continue
            ident = request['id']
            if ident is not None and type(ident) not in (str, int, float):
                raise ValueError('invalid id')
            if isinstance(ident, float) and not math.isfinite(ident):
                raise ValueError('invalid id')
            if 'params' in request and not isinstance(request['params'], dict):
                raise ValueError('invalid params')
            if method == 'initialize':
                params = request.get('params', {})
                if not isinstance(params, dict):
                    raise ValueError('invalid initialize params')
                requested = params.get('protocolVersion')
                info = params.get('clientInfo')
                if (not isinstance(requested, str) or not isinstance(params.get('capabilities'), dict)
                        or not isinstance(info, dict) or not isinstance(info.get('name'), str)
                        or not isinstance(info.get('version'), str)):
                    raise ValueError('invalid initialize params')
                initialized = True
                version = requested if requested in ('2024-11-05', '2025-03-26', '2025-06-18') else '2025-03-26'
                result = {'protocolVersion': version, 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'kizuna', 'version': '1.0'}}
            elif not initialized:
                raise ValueError('initialize first')
            elif method == 'tools/list':
                result = {'tools': TOOLS}
            elif method == 'tools/call':
                try:
                    result = call_tool(request.get('params'), workspace, checks, patches)
                except (ValueError, OSError, UnicodeError, Failure) as exc:
                    result = {'content': [{'type': 'text', 'text': str(exc)}], 'isError': True}
            else:
                print(json.dumps({'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32601, 'message': 'Method not found'}}), flush=True)
                continue
            print(json.dumps({'jsonrpc': '2.0', 'id': ident, 'result': result}), flush=True)
        except (ValueError, TypeError, AttributeError) as exc:
            ident = request.get('id') if isinstance(request, dict) else None
            if ident is not None and (type(ident) not in (str, int, float) or (isinstance(ident, float) and not math.isfinite(ident))):
                ident = None
            print(json.dumps({'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32600, 'message': str(exc)}}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy', required=True)
    args = parser.parse_args()
    try:
        serve(*load_policy(args.policy))
    except (OSError, ValueError, UnicodeError, Failure) as exc:
        print('kizuna-mcp: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
