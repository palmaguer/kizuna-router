#!/usr/bin/env python3
"""Experimental, loopback-only Responses to Kizuna Chat bridge.

Run: python3 kizuna_responses.py --gateway http://127.0.0.1:PORT/v1 --port PORT
No authentication is provided: only run on a trusted local machine.
One client at a time is accepted. Output is buffered until the upstream stream
finishes, even if the client disconnects. Any upstream error leaves the bridge
latched closed; restart only after confirming generation has stopped. Loopback
and port checks do not authenticate the gateway or verify its backend routing.
Socket timeouts are inactivity limits, not a hard deadline against slow trickles.
"""
import argparse
import hashlib
import http.client
import ipaddress
import json
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from kizuna_router.gateway.server import FALLBACK_HEADER

MAX_BODY = 2 * 1024 * 1024
DEADLINE = 120


def unique_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON constant')))


def endpoint(url):
    parsed = urlsplit(url)
    try:
        ip = ipaddress.ip_address(parsed.hostname)
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError('gateway requires numeric IPv4 loopback')
    if (ip.version != 4 or not ip.is_loopback or parsed.scheme != 'http' or not port
            or port == 11434 or parsed.path != '/v1' or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError('gateway requires explicit loopback HTTP /v1 URL, not Ollama')
    return str(ip), port


def fields(obj, allowed, required=()):
    if not isinstance(obj, dict) or set(obj) - set(allowed) or set(required) - set(obj):
        raise ValueError('unsupported or missing fields')


def string(value):
    if not isinstance(value, str) or not value:
        raise ValueError('expected nonempty string')
    return value


def validate_patch(text):
    """Validate a deliberately restricted subset of Codex 0.177.4's grammar."""
    if not isinstance(text, str) or len(text) > 256 * 1024:
        raise ValueError('invalid patch size or type')
    try:
        if len(text.encode('utf-8')) > 256 * 1024:
            raise ValueError('patch too large')
    except UnicodeError:
        raise ValueError('invalid patch encoding')
    if any(ord(c) < 32 and c not in '\n\t' or ord(c) == 127 for c in text):
        raise ValueError('invalid patch control character')
    lines = text.split('\n')
    if lines[-1] == '':
        lines.pop()
    if len(lines) < 3 or lines[0] != '*** Begin Patch' or lines[-1] != '*** End Patch':
        raise ValueError('invalid patch envelope')

    def path(value):
        if (not value or value != value.strip() or '\\' in value or ':' in value or '\t' in value or value.startswith('/')
                or any(part in ('', '.', '..') for part in value.split('/'))):
            raise ValueError('invalid patch path')

    i, end = 1, len(lines) - 1
    while i < end:
        line = lines[i]
        if line.startswith('*** Add File: '):
            path(line[len('*** Add File: '):]); i += 1
            start = i
            while i < end and lines[i].startswith('+'):
                i += 1
            if i == start:
                raise ValueError('empty add hunk')
        elif line.startswith('*** Delete File: '):
            path(line[len('*** Delete File: '):]); i += 1
        elif line.startswith('*** Update File: '):
            path(line[len('*** Update File: '):]); i += 1
            if i < end and lines[i].startswith('*** Move to: '):
                path(lines[i][len('*** Move to: '):]); i += 1
            changed = False
            while i < end:
                part = lines[i]
                if part == '@@' or (part.startswith('@@ ') and len(part) > 3):
                    i += 1
                elif part.startswith(('+', '-', ' ')):
                    changed = changed or part[0] in '+-'
                    i += 1
                else:
                    break
            if not changed:
                raise ValueError('empty update hunk')
            if i < end and lines[i] == '*** End of File':
                i += 1
        else:
            raise ValueError('invalid patch hunk')
    if i != end:
        raise ValueError('invalid patch')


def translate_request(payload):
    fields(payload, {'model', 'stream', 'input', 'instructions', 'tools', 'tool_choice',
                     'parallel_tool_calls', 'store', 'reasoning', 'include',
                     'prompt_cache_key', 'client_metadata', 'max_output_tokens'},
           {'model', 'stream', 'input'})
    string(payload['model'])
    if payload['stream'] is not True or not isinstance(payload['input'], list) or not payload['input']:
        raise ValueError('stream and nonempty input required')
    if payload.get('store', False) is not False or payload.get('tool_choice', 'auto') != 'auto':
        raise ValueError('unsupported request option')
    if 'parallel_tool_calls' in payload and not isinstance(payload['parallel_tool_calls'], bool):
        raise ValueError('invalid parallel tool calls')
    if payload.get('reasoning', {}) not in ({}, {'summary': 'auto'}):
        raise ValueError('reasoning mode unsupported')
    if payload.get('include', ['reasoning.encrypted_content']) != ['reasoning.encrypted_content']:
        raise ValueError('include unsupported')
    if 'prompt_cache_key' in payload:
        string(payload['prompt_cache_key'])
    if 'client_metadata' in payload and (not isinstance(payload['client_metadata'], dict) or
            any(not isinstance(k, str) or not isinstance(v, str) for k, v in payload['client_metadata'].items())):
        raise ValueError('invalid metadata')
    messages = []
    if 'instructions' in payload:
        messages.append({'role': 'system', 'content': string(payload['instructions'])})
    pending, seen = {}, set()
    for item in payload['input']:
        if not isinstance(item, dict):
            raise ValueError('invalid input item')
        kind = item.get('type', 'message')
        if kind == 'message':
            fields(item, {'type', 'id', 'role', 'content', 'status'}, {'role', 'content'})
            if pending or item.get('status', 'completed') != 'completed':
                raise ValueError('unresolved tool call or incomplete message')
            role = item['role']
            if role not in ('developer', 'system', 'user', 'assistant'):
                raise ValueError('invalid role')
            content = item['content']
            if isinstance(content, list):
                text = []
                for part in content:
                    fields(part, {'type', 'text', 'annotations'}, {'type', 'text'})
                    if part['type'] not in ('input_text', 'output_text') or not isinstance(part['text'], str) or part.get('annotations', []) != []:
                        raise ValueError('unsupported content')
                    text.append(part['text'])
                content = ''.join(text)
            if not isinstance(content, str):
                raise ValueError('invalid content')
            messages.append({'role': 'system' if role == 'developer' else role, 'content': content})
        elif kind in ('function_call', 'custom_tool_call'):
            custom = kind == 'custom_tool_call'
            fields(item, {'type', 'id', 'call_id', 'name', 'input', 'status'} if custom else {'type', 'id', 'call_id', 'name', 'namespace', 'arguments', 'status'}, {'call_id', 'name', 'input' if custom else 'arguments'})
            if item.get('status', 'completed') != 'completed':
                raise ValueError('incomplete call')
            cid, name = string(item['call_id']), string(item['name'])
            if custom and (name != 'apply_patch' or not any(t.get('type') == 'custom' and t.get('name') == name for t in payload.get('tools', []) if isinstance(t, dict)) or not isinstance(item['input'], str)):
                raise ValueError('invalid custom call')
            if not custom and name == 'apply_patch' and 'namespace' not in item and any(
                    isinstance(t, dict) and t.get('type') == 'custom' and t.get('name') == name
                    for t in payload.get('tools', [])):
                raise ValueError('custom call cannot be function history')
            if custom:
                validate_patch(item['input'])
            arguments = json.dumps({'input': item['input']}, ensure_ascii=False) if custom else string(item['arguments'])
            if 'namespace' in item:
                name = string(item['namespace']) + '__' + name
            if cid in seen or not isinstance(unique_json(arguments), dict):
                raise ValueError('invalid call')
            seen.add(cid)
            call = {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}
            if pending:
                if messages[-1].get('role') != 'assistant':
                    raise ValueError('tool call after output')
                messages[-1]['tool_calls'].append(call)
            else:
                messages.append({'role': 'assistant', 'content': None, 'tool_calls': [call]})
            pending[cid] = custom
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            fields(item, {'type', 'id', 'call_id', 'output', 'status'}, {'call_id', 'output'})
            cid = item['call_id']
            if cid not in pending or pending[cid] != (kind == 'custom_tool_call_output') or not isinstance(item['output'], str) or item.get('status', 'completed') != 'completed':
                raise ValueError('invalid tool output')
            del pending[cid]
            messages.append({'role': 'tool', 'tool_call_id': cid, 'content': item['output']})
        else:
            raise ValueError('unsupported input item')
    if pending:
        raise ValueError('unresolved tool calls')
    out = {'model': payload['model'], 'stream': True, 'messages': messages}
    tools = payload.get('tools', [])
    if not isinstance(tools, list):
        raise ValueError('invalid tools')
    converted = []
    flattened = []
    names = set()
    for tool in tools:
        if isinstance(tool, dict) and tool.get('type') == 'namespace':
            fields(tool, {'type', 'name', 'description', 'tools'}, {'type', 'name', 'tools'})
            namespace = string(tool['name'])
            if not isinstance(tool['tools'], list) or ('description' in tool and not isinstance(tool['description'], str)):
                raise ValueError('invalid namespace')
            for child in tool['tools']:
                if not isinstance(child, dict):
                    raise ValueError('invalid namespace tool')
                child = dict(child)
                child['name'] = namespace + '__' + string(child.get('name'))
                flattened.append(child)
        else:
            flattened.append(tool)
    for tool in flattened:
        if isinstance(tool, dict) and tool.get('type') == 'custom':
            fields(tool, {'type', 'name', 'description', 'format'}, {'type', 'name', 'description', 'format'})
            fmt = tool['format']
            fields(fmt, {'type', 'syntax', 'definition'}, {'type', 'syntax', 'definition'})
            if (tool['name'] != 'apply_patch' or tool['description'] != 'The `apply_patch` tool can be used to edit files. This is a FREEFORM tool, so do not wrap the patch in JSON.'
                    or fmt['type'] != 'grammar' or fmt['syntax'] != 'lark'
                    or not isinstance(fmt['definition'], str)
                    or hashlib.sha256(fmt['definition'].encode()).hexdigest() != 'd6367f4826ed608c424b0a308f3d6163527df63c22513d089b91863552f8bfeb'):
                raise ValueError('unsupported custom tool')
            tool = {'type': 'function', 'name': 'apply_patch',
                    'description': 'Apply a patch. Put the complete freeform patch text in the input string.',
                    'parameters': {'type': 'object', 'properties': {'input': {'type': 'string'}},
                                   'required': ['input'], 'additionalProperties': False}}
        fields(tool, {'type', 'name', 'description', 'parameters', 'strict'}, {'type', 'name', 'parameters'})
        if tool['type'] != 'function' or tool.get('strict', False) is not False or not isinstance(tool['parameters'], dict):
            raise ValueError('unsupported tool')
        function = {'name': string(tool['name']), 'parameters': tool['parameters']}
        if function['name'] in names:
            raise ValueError('ambiguous tool name')
        names.add(function['name'])
        if 'description' in tool:
            if not isinstance(tool['description'], str):
                raise ValueError('invalid tool description')
            function['description'] = tool['description']
        converted.append({'type': 'function', 'function': function})
    if converted:
        out['tools'] = converted
    if 'max_output_tokens' in payload:
        limit = payload['max_output_tokens']
        if type(limit) is not int or limit <= 0:
            raise ValueError('invalid output limit')
        out['max_completion_tokens'] = limit
    return out


class GatewayHTTP4xx(ValueError):
    pass


class GatewayHTTP503(ValueError):
    pass


class GatewayModelsUnavailable(ValueError):
    pass


class GatewayHTTPError(ValueError):
    pass


class GatewayModelMismatch(ValueError):
    pass


class GatewayIncomplete(ValueError):
    pass


def gateway_reply(address, request):
    connection = http.client.HTTPConnection(*address, timeout=DEADLINE)
    deadline = time.monotonic() + DEADLINE
    try:
        connection.request('POST', '/v1/chat/completions', json.dumps(request).encode(),
                           {'Content-Type': 'application/json', 'Connection': 'close'})
        response = connection.getresponse()
        if response.status == 424:
            raise GatewayModelsUnavailable()
        if 400 <= response.status < 500:
            raise GatewayHTTP4xx()
        if response.status == 503:
            raise GatewayHTTP503()
        if response.status != 200:
            raise GatewayHTTPError()
        if response.getheader('Content-Type', '').split(';')[0] != 'text/event-stream':
            raise ValueError('gateway rejected request')
        fallback = response.getheader(FALLBACK_HEADER)
        if fallback is not None and (not fallback.isascii() or not fallback.isprintable()
                                     or any(character.isspace() for character in fallback)):
            raise ValueError('invalid fallback model header')
        total, content, calls, finish, done = 0, [], [], None, False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('gateway deadline exceeded')
            response.fp.raw._sock.settimeout(remaining)
            line = response.readline(MAX_BODY + 1)
            total += len(line)
            if not line:
                raise GatewayIncomplete()
            if not line.endswith(b'\n') or total > MAX_BODY:
                raise ValueError('incomplete or oversized gateway stream')
            line = line.strip()
            if not line:
                continue
            if not line.startswith(b'data: '):
                raise ValueError('invalid gateway stream')
            data = line[6:]
            if data == b'[DONE]':
                done = True
                break
            chunk = unique_json(data)
            fields(chunk, {'id', 'object', 'created', 'model', 'choices', 'system_fingerprint'},
                   {'object', 'model', 'choices'})
            if chunk['model'] != request['model']:
                raise GatewayModelMismatch()
            if chunk['object'] != 'chat.completion.chunk':
                raise ValueError('invalid gateway chunk')
            choices = chunk.get('choices')
            if not isinstance(choices, list) or len(choices) != 1 or finish is not None:
                raise ValueError('invalid gateway choices')
            choice = choices[0]
            fields(choice, {'index', 'delta', 'finish_reason'}, {'index', 'delta', 'finish_reason'})
            if choice['index'] != 0:
                raise ValueError('invalid choice index')
            delta = choice['delta']
            fields(delta, {'role', 'content', 'tool_calls'})
            if delta.get('role', 'assistant') != 'assistant':
                raise ValueError('invalid role')
            if 'content' in delta:
                if not isinstance(delta['content'], str):
                    raise ValueError('invalid content')
                content.append(delta['content'])
            for call in delta.get('tool_calls', []):
                fields(call, {'id', 'type', 'function', 'index'}, {'id', 'type', 'function', 'index'})
                fields(call['function'], {'name', 'arguments'}, {'name', 'arguments'})
                if call['type'] != 'function' or call['index'] != len(calls):
                    raise ValueError('invalid call index')
                string(call['id']); string(call['function']['name'])
                allowed_names = {tool['function']['name'] for tool in request.get('tools', [])}
                if call['function']['name'] not in allowed_names or any(c['id'] == call['id'] for c in calls):
                    raise ValueError('unknown tool or duplicate call id')
                if not isinstance(unique_json(call['function']['arguments']), dict):
                    raise ValueError('invalid call arguments')
                calls.append(call)
            finish = choice['finish_reason']
            if finish not in (None, 'stop', 'tool_calls'):
                raise GatewayIncomplete()
        if not done or finish is None or (finish == 'tool_calls') != bool(calls):
            raise GatewayIncomplete()
        return ''.join(content), calls, fallback
    finally:
        connection.close()


def events(model, text, calls, namespaces=None, custom_names=()):
    namespaces = namespaces or {}
    response = {'id': 'resp_' + uuid.uuid4().hex, 'object': 'response', 'created_at': int(time.time()),
                'status': 'in_progress', 'model': model, 'output': []}
    yield {'type': 'response.created', 'response': dict(response)}
    if text:
        item = {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'status': 'completed',
                'role': 'assistant', 'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}
        response['output'].append(item)
        yield {'type': 'response.output_item.done', 'output_index': len(response['output']) - 1, 'item': item}
    for call in calls:
        if call['function']['name'] in custom_names:
            item = {'id': 'ctc_' + uuid.uuid4().hex, 'type': 'custom_tool_call', 'status': 'completed',
                    'call_id': call['id'], 'name': call['function']['name'], 'input': unique_json(call['function']['arguments'])['input']}
        else:
            item = {'id': 'fc_' + uuid.uuid4().hex, 'type': 'function_call', 'status': 'completed',
                    'call_id': call['id'], 'name': call['function']['name'], 'arguments': call['function']['arguments']}
        if item['name'] in namespaces:
            item['namespace'], item['name'] = namespaces[item['name']]
        response['output'].append(item)
        yield {'type': 'response.output_item.done', 'output_index': len(response['output']) - 1, 'item': item}
    response['status'] = 'completed'
    yield {'type': 'response.completed', 'response': response}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.close_connection = True
        try:
            if self.path != '/v1/responses':
                raise ValueError('unsupported path')
            sizes = self.headers.get_all('Content-Length', [])
            if len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit() or self.headers.get_all('Transfer-Encoding', []):
                raise ValueError('invalid length')
            length = int(sizes[0])
            if length <= 0 or length > MAX_BODY:
                raise ValueError('invalid length')
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError('incomplete request')
            payload = unique_json(raw)
            request = translate_request(payload)
            namespaces = {tool['name'] + '__' + child['name']: (tool['name'], child['name'])
                          for tool in payload.get('tools', []) if tool['type'] == 'namespace'
                          for child in tool['tools']}
            custom_names = {tool['name'] for tool in payload.get('tools', []) if tool['type'] == 'custom'}
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OSError):
            self.send_error(400, 'unsupported or invalid request')
            return
        try:
            stage = 'gateway_or_stream'
            text, calls, fallback = gateway_reply(self.server.gateway, request)
            stage = 'custom_call_validation'
            for call in calls:
                if call['function']['name'] in custom_names:
                    args = unique_json(call['function']['arguments'])
                    if set(args) != {'input'} or not isinstance(args['input'], str):
                        raise ValueError('invalid custom call arguments')
                    validate_patch(args['input'])
        except GatewayModelsUnavailable:
            self.send_error(424, 'requested model and configured fallback are unavailable')
            return
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OSError, http.client.HTTPException):
            # An interrupted stream cannot prove the backend stopped generating.
            self.server.uncertain = True
            self.server.last_failure = stage
            try:
                print('kizuna-responses: latched: ' + stage, file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass
            self.send_error(502, 'gateway failed or returned invalid stream')
            return
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            if fallback is not None:
                self.send_header(FALLBACK_HEADER, fallback)
            self.end_headers()
            for event in events(request['model'], text, calls, namespaces, custom_names):
                self.wfile.write(('event: ' + event['type'] + '\ndata: ' + json.dumps(event, ensure_ascii=False) + '\n\n').encode())
                self.wfile.flush()
        except OSError:
            pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, gateway):
        host = ipaddress.ip_address(address[0])
        if host.version != 4 or not host.is_loopback:
            raise ValueError('listener must use numeric IPv4 loopback')
        self.gateway = endpoint(gateway)
        self.slot = threading.BoundedSemaphore(1)
        self.uncertain = False
        self.last_failure = None
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.slot.acquire(blocking=False):
            self.reject_busy(request)
            return
        if self.uncertain:
            self.slot.release()
            self.reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slot.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slot.release()

    def reject_busy(self, request):
        try:
            request.settimeout(0.1)
            request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
        except OSError:
            pass
        self.shutdown_request(request)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gateway', required=True)
    parser.add_argument('--port', required=True, type=int)
    args = parser.parse_args()
    server = Server(('127.0.0.1', args.port), args.gateway)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
