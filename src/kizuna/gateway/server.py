"""Opt-in loopback-only relay for cooperative local chat clients.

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
import json
import math
import sys
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kizuna.config.runtime import load_runtime_settings
from kizuna.backends import runtime_for
from kizuna.runtime.backend import Failure
from kizuna.runtime.controller import Controller, STATE
from kizuna.http import content_length, local_address, origin_address, read_bounded, unique_json
from kizuna.runtime.lease import LaneBusy, ModelsUnavailable, inference_lease

MAX_BODY = 1024 * 1024
BODY_SECONDS = 15
QUEUE_SECONDS = 2.0
MAX_WAITERS = 32
FALLBACK_HEADER = 'X-Kizuna-Fallback-Model'


class GatewayBusy(Failure):
    pass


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
    calls = set()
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
                    calls.add(call['id'])
                    seen_calls.add(call['id'])
                    item['tool_calls'].append(call)
            translated.append(item)
        elif role == 'tool':
            if (set(message) != {'role', 'content', 'tool_call_id'} or not isinstance(content, str)
                    or not isinstance(message.get('tool_call_id'), str) or message['tool_call_id'] not in calls):
                raise ValueError('invalid tool result')
            calls.remove(message['tool_call_id'])
            translated.append(message)
        else:
            raise ValueError('invalid role')
    if calls:
        raise ValueError('unresolved tool calls')
    return controller.by_tag[tag], translated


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
                finish, final = self.server.controller.api.stream(selected, messages, tools, buffered.append, limit)
            for delta in buffered:
                emit(delta, None)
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
                reply, calls, finish = self.server.controller.api.complete(selected, messages, tools, payload.get('max_completion_tokens'))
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
        origin_address(controller.api.base)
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


def configured_gateway(settings, port=11435, *, queue_seconds=QUEUE_SECONDS,
                       max_waiters=MAX_WAITERS, allow_unload=False):
    data, (endpoint, models, roles) = settings
    connection = data.get('connection')
    fallback = models[connection['fallback']].tag if connection else None
    controller = Controller(runtime_for(data, endpoint), STATE, models, roles)
    return Gateway(('127.0.0.1', port), controller, queue_seconds, max_waiters,
                   allow_unload, fallback=fallback)


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
    parser.add_argument('--port', type=int, default=11435)
    parser.add_argument('--queue-seconds', type=float, default=QUEUE_SECONDS,
                        help='maximum admission and lock wait in seconds (0 < seconds <= 60)')
    parser.add_argument('--max-waiters', type=int, default=MAX_WAITERS)
    parser.add_argument('--config-file', type=Path, help='override the user runtime configuration')
    parser.add_argument('--allow-unload', action='store_true', help='enable automatic managed switching; only if external clients are idle')
    args = parser.parse_args(argv)
    try:
        settings = load_runtime_settings(args.config_file)
        with configured_gateway(settings, args.port, queue_seconds=args.queue_seconds,
                                max_waiters=args.max_waiters, allow_unload=args.allow_unload) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (Failure, OSError, ValueError) as exc:
        print(f'{prog or "kizuna-gateway"}: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
