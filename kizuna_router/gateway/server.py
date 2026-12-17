"""Opt-in loopback-only relay for cooperative Ollama chat clients.

Only POST /v1/chat/completions is supported, with text and function tools.
Optional switching requires explicit --allow-unload and canonical config. Other local
processes can bypass these cooperative locks. A failed or ambiguous upstream
request leaves an inference marker for manual recovery.
"""
import argparse
import collections
import contextlib
import threading
import http.client
import ipaddress
import json
import math
import socket
import sys
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kizuna_router.config.runtime import load_runtime_settings
from kizuna_router.runtime.controller import Controller, Failure, STATE
from kizuna_router.runtime.lease import LaneBusy, ModelsUnavailable, inference_lease
from kizuna_router.runtime.ollama import Ollama

MAX_BODY = 1024 * 1024
MAX_REPLY = 16 * 1024 * 1024
BODY_SECONDS = 15
UPSTREAM_SECONDS = 600
QUEUE_SECONDS = 2.0
MAX_WAITERS = 32
FALLBACK_HEADER = 'X-Kizuna-Fallback-Model'


class GatewayBusy(Failure):
    pass


def local_address(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def upstream_address(controller):
    if not isinstance(controller.api, Ollama):
        raise ValueError('only the existing Ollama runtime is supported')
    url = urllib.parse.urlsplit(controller.api.base)
    try:
        port = url.port or 80
    except ValueError as exc:
        raise ValueError('invalid Ollama port') from exc
    if (url.scheme != 'http' or not url.hostname or not local_address(url.hostname)
            or url.username is not None or url.password is not None or url.path
            or url.query or url.fragment):
        raise ValueError('Ollama must use an exact loopback HTTP origin')
    return url.hostname, port


def unique_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON number')))


def read_bounded(stream, sock, length, limit, seconds):
    if length < 0 or length > limit:
        raise ValueError('body size exceeds limit')
    deadline = time.monotonic() + seconds
    result = bytearray()
    while len(result) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('body deadline exceeded')
        sock.settimeout(remaining)
        chunk = stream.read1(min(65536, length - len(result)))
        if not chunk:
            raise ValueError('truncated body')
        result.extend(chunk)
    return bytes(result)


def content_length(headers, limit):
    values = headers.get_all('Content-Length', [])
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit():
        raise ValueError('one Content-Length is required')
    if headers.get_all('Transfer-Encoding', []):
        raise ValueError('transfer encoding is not supported')
    length = int(values[0])
    if length > limit:
        raise ValueError('body size exceeds limit')
    return length


def validate_request(payload, controller):
    if not isinstance(payload, dict) or set(payload) - {'model', 'messages', 'stream', 'tools', 'stream_options', 'max_completion_tokens'}:
        raise ValueError('unsupported request fields')
    if 'stream' in payload and not isinstance(payload['stream'], bool):
        raise ValueError('stream must be boolean')
    if 'stream_options' in payload:
        options = payload['stream_options']
        if (not payload.get('stream') or not isinstance(options, dict)
                or set(options) != {'include_usage'} or options['include_usage'] is not True):
            raise ValueError('unsupported stream options')
    if 'max_completion_tokens' in payload and (type(payload['max_completion_tokens']) is not int or payload['max_completion_tokens'] <= 0):
        raise ValueError('invalid completion limit')
    tag = payload.get('model')
    if not isinstance(tag, str) or tag not in controller.by_tag:
        raise ValueError('unknown model')
    messages = payload.get('messages')
    if not isinstance(messages, list) or not messages:
        raise ValueError('messages must be a nonempty list')
    tools = payload.get('tools', [])
    if not isinstance(tools, list):
        raise ValueError('invalid tools')
    for tool in tools:
        if (not isinstance(tool, dict) or set(tool) != {'type', 'function'} or tool['type'] != 'function'
                or not isinstance(tool['function'], dict)
                or set(tool['function']) - {'name', 'description', 'parameters', 'strict'}
                or ('strict' in tool['function'] and tool['function']['strict'] is not False)
                or not isinstance(tool['function'].get('name'), str) or not tool['function']['name']
                or not isinstance(tool['function'].get('parameters'), dict)
                or ('description' in tool['function'] and not isinstance(tool['function']['description'], str))):
            raise ValueError('invalid tool')
    translated = []
    calls = {}
    seen_calls = set()
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError('invalid message')
        role = message.get('role')
        content = message.get('content')
        if role == 'user' and isinstance(content, list):
            if not content or any(
                not isinstance(part, dict) or set(part) != {'type', 'text'}
                or part['type'] != 'text' or not isinstance(part['text'], str)
                for part in content
            ):
                raise ValueError('invalid user content')
            content = ''.join(part['text'] for part in content)
        if calls and role != 'tool':
            raise ValueError('unresolved tool calls')
        if role in ('system', 'user', 'assistant'):
            if set(message) - {'role', 'content', 'tool_calls'} or (not isinstance(content, str) and not (role == 'assistant' and content is None)):
                raise ValueError('invalid message')
            item = {'role': role, 'content': content or ''}
            if 'tool_calls' in message:
                if role != 'assistant' or not isinstance(message['tool_calls'], list) or not message['tool_calls']:
                    raise ValueError('invalid tool calls')
                item['tool_calls'] = []
                for call in message['tool_calls']:
                    if (not isinstance(call, dict) or set(call) != {'id', 'type', 'function'}
                            or call['type'] != 'function' or not isinstance(call['id'], str) or not call['id']
                            or call['id'] in seen_calls or not isinstance(call['function'], dict)
                            or set(call['function']) != {'name', 'arguments'}
                            or not isinstance(call['function']['name'], str) or not call['function']['name']
                            or not isinstance(call['function']['arguments'], str)):
                        raise ValueError('invalid tool call')
                    args = unique_json(call['function']['arguments'])
                    if not isinstance(args, dict):
                        raise ValueError('invalid tool arguments')
                    name = call['function']['name']
                    calls[call['id']] = name
                    seen_calls.add(call['id'])
                    item['tool_calls'].append({'function': {'name': name, 'arguments': args}})
            translated.append(item)
        elif role == 'tool':
            if (set(message) != {'role', 'content', 'tool_call_id'} or not isinstance(content, str)
                    or not isinstance(message.get('tool_call_id'), str) or message['tool_call_id'] not in calls):
                raise ValueError('invalid tool result')
            translated.append({'role': 'tool', 'content': content, 'tool_name': calls.pop(message['tool_call_id'])})
        else:
            raise ValueError('invalid role')
    if calls:
        raise ValueError('unresolved tool calls')
    return controller.by_tag[tag], translated


def translated_calls(message):
    calls = message.get('tool_calls', [])
    if not isinstance(calls, list):
        raise Failure('invalid tool calls')
    result = []
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
            raise Failure('invalid tool call')
        function = call['function']
        if not isinstance(function.get('name'), str) or not function['name'] or not isinstance(function.get('arguments'), dict):
            raise Failure('invalid tool call')
        result.append({'id': 'call_' + uuid.uuid4().hex, 'type': 'function',
                       'function': {'name': function['name'],
                                    'arguments': json.dumps(function['arguments'], ensure_ascii=False)}})
    return result


def call_upstream(controller, model, messages, tools, limit=None):
    host, port = upstream_address(controller)
    data = {'model': model.tag, 'messages': messages, 'stream': False,
            'keep_alive': '30m', 'options': {'num_ctx': model.context}}
    if limit is not None:
        data['options']['num_predict'] = limit
    if tools:
        data['tools'] = tools
    body = json.dumps(data).encode()
    conn = http.client.HTTPConnection(host, port, timeout=UPSTREAM_SECONDS)
    deadline = time.monotonic() + UPSTREAM_SECONDS
    try:
        conn.request('POST', '/api/chat', body, {'Content-Type': 'application/json', 'Connection': 'close'})
        if conn.sock:
            conn.sock.settimeout(max(0.001, deadline - time.monotonic()))
        response = conn.getresponse()
        if response.status != 200:
            raise Failure('upstream returned an error')
        # HTTPConnection may detach its socket for Connection: close; the
        # response's buffered reader still owns it.
        sock = response.fp.raw._sock
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('upstream deadline exceeded')
        encodings = response.headers.get_all('Transfer-Encoding', [])
        if encodings == ['chunked'] and not response.headers.get_all('Content-Length', []):
            raw = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('upstream deadline exceeded')
                sock.settimeout(remaining)
                chunk = response.read1(min(65536, MAX_REPLY + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > MAX_REPLY:
                    raise Failure('upstream body too large')
            raw = bytes(raw)
        else:
            length = content_length(response.headers, MAX_REPLY)
            raw = read_bounded(response.fp, sock, length, MAX_REPLY, remaining)
        reply = unique_json(raw)
        if not isinstance(reply, dict):
            raise Failure('invalid upstream response')
        controller.check_response(reply, model)
        message = reply.get('message')
        if (not isinstance(message, dict) or message.get('role') != 'assistant'
                or not isinstance(message.get('content'), str)):
            raise Failure('invalid upstream message')
        calls = translated_calls(message)
        reason = reply.get('done_reason') or 'stop'
        if reason not in ('stop', 'length'):
            raise Failure('unknown finish reason')
        return reply, calls, 'tool_calls' if calls and reason == 'stop' else reason
    finally:
        conn.close()


def stream_upstream(controller, model, messages, tools, emit, limit=None):
    host, port = upstream_address(controller)
    data = {'model': model.tag, 'messages': messages, 'stream': True,
            'keep_alive': '30m', 'options': {'num_ctx': model.context}}
    if limit is not None:
        data['options']['num_predict'] = limit
    if tools:
        data['tools'] = tools
    body = json.dumps(data).encode()
    conn = http.client.HTTPConnection(host, port, timeout=UPSTREAM_SECONDS)
    deadline = time.monotonic() + UPSTREAM_SECONDS
    total = 0
    call_index = 0
    try:
        conn.request('POST', '/api/chat', body, {'Content-Type': 'application/json', 'Connection': 'close'})
        response = conn.getresponse()
        if response.status != 200:
            raise Failure('upstream returned an error')
        sock = response.fp.raw._sock
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('upstream deadline exceeded')
            sock.settimeout(remaining)
            line = response.readline(MAX_REPLY + 1)
            total += len(line)
            if not line or total > MAX_REPLY or not line.endswith(b'\n'):
                raise Failure('incomplete upstream stream')
            event = unique_json(line)
            if (not isinstance(event, dict) or event.get('model') != model.tag
                    or type(event.get('done')) is not bool):
                raise Failure('invalid upstream event')
            message = event.get('message')
            if (not isinstance(message, dict) or message.get('role') != 'assistant'
                    or not isinstance(message.get('content'), str)):
                raise Failure('invalid upstream message')
            if message['content']:
                emit({'content': message['content']}, None)
            for call in translated_calls(message):
                call['index'] = call_index
                emit({'tool_calls': [call]}, None)
                call_index += 1
            if event['done']:
                controller.check_response(event, model)
                reason = event.get('done_reason') or 'stop'
                if reason not in ('stop', 'length'):
                    raise Failure('unknown finish reason')
                return ('tool_calls' if call_index and reason == 'stop' else reason), event
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(BODY_SECONDS)

    def log_message(self, format, *args):
        pass  # Never log task contents.

    def send_json(self, status, obj, fallback=None):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        if fallback is not None:
            self.send_header(FALLBACK_HEADER, urllib.parse.quote(fallback, safe=':'))
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def unavailable(self, exc):
        print('kizuna-gateway: %r and fallback %r unavailable; request stopped' %
              (exc.requested, exc.fallback), file=sys.stderr, flush=True)
        self.send_json(424, {'error': {'code': 'models_unavailable',
                                      'message': str(exc), 'requested_model': exc.requested,
                                      'fallback_model': exc.fallback}})

    def stream_response(self, model, messages, tools, limit=None, include_usage=False):
        started = False
        disconnected = False
        created = int(time.time())
        response_id = 'chatcmpl-' + uuid.uuid4().hex
        fallback = None

        def emit(delta, finish):
            nonlocal started, disconnected
            if disconnected:
                return
            try:
                if not started:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Connection', 'close')
                    if fallback is not None:
                        self.send_header(FALLBACK_HEADER, urllib.parse.quote(fallback, safe=':'))
                    self.end_headers()
                    started = True
                    delta = dict(delta, role='assistant')
                chunk = {'id': response_id, 'object': 'chat.completion.chunk',
                         'created': created, 'model': model.tag,
                         'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
                self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
                self.wfile.flush()
            except OSError:
                disconnected = True

        try:
            buffered = []
            with self.server.inference_lease(model) as selected:
                fallback = selected.tag if selected != model else None
                finish, final = stream_upstream(self.server.controller, selected, messages, tools,
                                         lambda delta, finish: buffered.append((delta, finish)), limit)
            for delta, reason in buffered:
                emit(delta, reason)
            emit({}, finish)
            if include_usage and not disconnected:
                prompt, completion = final.get('prompt_eval_count'), final.get('eval_count')
                usage = None
                if type(prompt) is int and prompt >= 0 and type(completion) is int and completion >= 0:
                    usage = {'prompt_tokens': prompt, 'completion_tokens': completion, 'total_tokens': prompt + completion}
                chunk = {'id': response_id, 'object': 'chat.completion.chunk', 'created': created,
                         'model': model.tag, 'choices': [], 'usage': usage}
                self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
            if not disconnected:
                self.wfile.write(b'data: [DONE]\n\n')
                self.wfile.flush()
        except ModelsUnavailable as exc:
            self.unavailable(exc)
        except GatewayBusy:
            if not started and not disconnected:
                try:
                    self.send_json(503, {'error': {'code': 'gateway_busy', 'message': 'gateway busy or queue deadline exceeded'}})
                except OSError:
                    pass
        except (Failure, OSError, ValueError, TypeError, KeyError, RecursionError, http.client.HTTPException):
            if not started and not disconnected:
                try:
                    self.send_json(502, {'error': {'code': 'inference_uncertain', 'message': 'inference failed or could not be verified; inspect controller status'}})
                except OSError:
                    pass

    def do_POST(self):
        self.close_connection = True
        if self.path != '/v1/chat/completions':
            self.send_json(404, {'error': {'message': 'not found'}})
            return
        try:
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('application/json required')
            length = content_length(self.headers, MAX_BODY)
            raw = read_bounded(self.rfile, self.connection, length, MAX_BODY, BODY_SECONDS)
            payload = unique_json(raw)
            model, messages = validate_request(payload, self.server.controller)
        except (ValueError, TypeError, UnicodeError, OSError, RecursionError):
            self.send_json(400, {'error': {'message': 'invalid request'}})
            return
        tools = [{'type': tool['type'], 'function': {k: v for k, v in tool['function'].items() if k != 'strict'}}
                 for tool in payload.get('tools', [])]
        if payload.get('stream'):
            self.stream_response(model, messages, tools, payload.get('max_completion_tokens'),
                                 payload.get('stream_options', {}).get('include_usage', False))
            return
        try:
            with self.server.inference_lease(model) as selected:
                reply, calls, finish = call_upstream(self.server.controller, selected, messages, tools, payload.get('max_completion_tokens'))
        except ModelsUnavailable as exc:
            self.unavailable(exc)
            return
        except GatewayBusy:
            self.send_json(503, {'error': {'code': 'gateway_busy', 'message': 'gateway busy or queue deadline exceeded'}})
            return
        except (Failure, OSError, ValueError, TypeError, KeyError, RecursionError, http.client.HTTPException):
            self.send_json(502, {'error': {'code': 'inference_uncertain', 'message': 'inference failed or could not be verified; inspect controller status'}})
            return
        message = {'role': 'assistant', 'content': reply['message']['content']}
        if calls:
            message['tool_calls'] = calls
        result = {'id': 'chatcmpl-' + uuid.uuid4().hex, 'object': 'chat.completion',
                  'created': int(time.time()), 'model': model.tag,
                  'choices': [{'index': 0, 'message': message, 'finish_reason': finish}]}
        self.send_json(200, result, selected.tag if selected != model else None)


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, controller, queue_seconds=QUEUE_SECONDS, max_waiters=MAX_WAITERS,
                 allow_unload=False, *, fallback=None):
        if not local_address(address[0]) or ':' in address[0]:
            raise ValueError('gateway listener must be IPv4 loopback')
        upstream_address(controller)
        if (not isinstance(queue_seconds, (int, float)) or isinstance(queue_seconds, bool)
                or not math.isfinite(queue_seconds) or not 0 < queue_seconds <= 60
                or type(max_waiters) is not int or not 1 <= max_waiters <= 1024):
            raise ValueError('invalid gateway queue limits')
        self.controller = controller
        if type(allow_unload) is not bool:
            raise ValueError('allow_unload must be boolean')
        self.allow_unload = allow_unload
        if fallback is not None and fallback not in controller.by_tag:
            raise ValueError('fallback must be a managed model')
        self.fallback = fallback
        self.queue_seconds = queue_seconds
        self.max_waiters = max_waiters
        self._condition = threading.Condition()
        self._waiters = collections.deque()
        self._active = False
        super().__init__(address, Handler)

    @contextlib.contextmanager
    def inference_lease(self, model):
        deadline = time.monotonic() + self.queue_seconds
        ticket = object()
        admitted = False
        with self._condition:
            if len(self._waiters) >= self.max_waiters:
                raise GatewayBusy('queue full')
            self._waiters.append(ticket)
            try:
                while self._active or self._waiters[0] is not ticket:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise GatewayBusy('queue deadline exceeded')
                    self._condition.wait(remaining)
                if time.monotonic() >= deadline:
                    raise GatewayBusy('queue deadline exceeded')
                self._waiters.popleft()
                self._active = admitted = True
            finally:
                if not admitted:
                    self._waiters.remove(ticket)
                    self._condition.notify_all()
        try:
            while True:
                if time.monotonic() >= deadline:
                    raise GatewayBusy('lane deadline exceeded')
                lease = inference_lease(self.controller, model, self.allow_unload, fallback=self.fallback)
                try:
                    selected = lease.__enter__()
                    break
                except LaneBusy as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise GatewayBusy('lane deadline exceeded') from exc
                    time.sleep(min(0.025, remaining))
            with contextlib.ExitStack() as stack:
                stack.push(lease)
                if selected != model:
                    print('kizuna-gateway: %r unavailable; using fallback %r' %
                          (model.tag, selected.tag), file=sys.stderr, flush=True)
                yield selected
        finally:
            with self._condition:
                self._active = False
                self._condition.notify_all()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=11435)
    parser.add_argument('--queue-seconds', type=float, default=QUEUE_SECONDS,
                        help='maximum admission and lock wait in seconds (0 < seconds <= 60)')
    parser.add_argument('--max-waiters', type=int, default=MAX_WAITERS)
    parser.add_argument('--config-file', type=Path, help='override the user runtime configuration')
    parser.add_argument('--allow-unload', action='store_true', help='enable automatic managed switching; only if external clients are idle')
    args = parser.parse_args(argv)
    try:
        options = {}
        data, (endpoint, models, roles) = load_runtime_settings(args.config_file)
        if 'connection' in data:
            options['fallback'] = models[data['connection']['fallback']].tag
        controller = Controller(Ollama(endpoint), STATE, models, roles)
        with Gateway(('127.0.0.1', args.port), controller, args.queue_seconds, args.max_waiters,
                     args.allow_unload, **options) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (Failure, OSError, ValueError) as exc:
        print('kizuna-gateway: {}'.format(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
