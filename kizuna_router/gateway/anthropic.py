#!/usr/bin/env python3
"""Experimental fail-closed Anthropic Messages bridge; loopback only.

All output is buffered until the guarded gateway completes. Token usage is
unavailable from the gateway and is reported as zero, not measured usage.
The gateway URL is not authenticated. This bridge does not enforce leases;
it relies on the operator connecting it to the actual guarded gateway.
"""
import argparse
import json
import sys
import uuid
from http.server import BaseHTTPRequestHandler

from kizuna_router.gateway.responses import (Server as BaseServer, endpoint, fields, gateway_reply, string, unique_json,
                              GatewayHTTP4xx, GatewayHTTP503, GatewayHTTPError, GatewayModelMismatch,
                              GatewayIncomplete, GatewayModelsUnavailable)
from kizuna_router.gateway.server import FALLBACK_HEADER, content_length, read_bounded

MAX_BODY = 1024 * 1024
BETA_TOKENS = {'claude-code-20250219', 'interleaved-thinking-2025-05-14', 'effort-2025-11-24'}


def valid_wire(path, headers, compat):
    if not compat:
        return path == '/v1/messages' and not headers
    if path not in ('/v1/messages', '/v1/messages?beta=true') or len(headers) > 1:
        return False
    if not headers:
        return True
    tokens = [x.strip() for x in headers[0].split(',')]
    return len(tokens) == len(set(tokens)) and all(x in BETA_TOKENS for x in tokens)


def text_fields(block, compat):
    fields(block, {'type', 'text', 'cache_control'} if compat else {'type', 'text'}, {'type', 'text'})
    if 'cache_control' in block and block['cache_control'] != {'type': 'ephemeral'}:
        raise ValueError('unsupported cache control')


def translate_request(payload, claude_code_no_cache=False):
    fields(payload, {'model', 'max_tokens', 'stream', 'messages', 'system', 'tools'} | ({'metadata'} if claude_code_no_cache else set()),
           {'model', 'max_tokens', 'stream', 'messages'})
    if 'metadata' in payload:
        metadata = payload['metadata']
        fields(metadata, {'user_id'}, {'user_id'})
        if not isinstance(metadata['user_id'], str) or len(metadata['user_id'].encode('utf-8')) > 4096:
            raise ValueError('invalid metadata')
    model = string(payload['model'])
    n = payload['max_tokens']
    if type(n) is not int or not 0 < n <= 131072 or payload['stream'] is not True:
        raise ValueError('unsupported limit or stream mode')
    tools = payload.get('tools', [])
    if not isinstance(tools, list):
        raise ValueError('invalid tools')
    converted, names = [], set()
    for tool in tools:
        fields(tool, {'name', 'description', 'input_schema'}, {'name', 'input_schema'})
        name = string(tool['name'])
        if name in names or not isinstance(tool['input_schema'], dict):
            raise ValueError('invalid tool')
        names.add(name)
        fn = {'name': name, 'parameters': tool['input_schema']}
        if 'description' in tool:
            if not isinstance(tool['description'], str):
                raise ValueError('invalid description')
            fn['description'] = tool['description']
        converted.append({'type': 'function', 'function': fn})
    messages = []
    system = payload.get('system')
    if system is not None:
        if isinstance(system, list):
            parts = []
            for block in system:
                text_fields(block, claude_code_no_cache)
                if block['type'] != 'text' or not isinstance(block['text'], str):
                    raise ValueError('invalid system')
                parts.append(block['text'])
            system = ''.join(parts)
        if not isinstance(system, str):
            raise ValueError('invalid system')
        messages.append({'role': 'system', 'content': system})
    source = payload['messages']
    if not isinstance(source, list) or not source:
        raise ValueError('invalid messages')
    pending, seen = set(), set()
    for item in source:
        fields(item, {'role', 'content'}, {'role', 'content'})
        role, content = item['role'], item['content']
        if role not in (('user', 'assistant', 'system') if claude_code_no_cache else ('user', 'assistant')) or (pending and role != 'user'):
            raise ValueError('invalid role or unresolved tool calls')
        if isinstance(content, str):
            if pending:
                raise ValueError('missing tool results')
            messages.append({'role': role, 'content': content})
            continue
        if not isinstance(content, list) or not content:
            raise ValueError('invalid content')
        texts, calls, results = [], [], []
        for block in content:
            if not isinstance(block, dict):
                raise ValueError('invalid block')
            kind = block.get('type')
            if kind == 'text':
                if calls or (role == 'user' and pending):
                    raise ValueError('unsupported content order')
                text_fields(block, claude_code_no_cache)
                if not isinstance(block['text'], str):
                    raise ValueError('invalid text')
                texts.append(block['text'])
            elif kind == 'tool_use' and role == 'assistant':
                fields(block, {'type', 'id', 'name', 'input'}, {'type', 'id', 'name', 'input'})
                cid, name = string(block['id']), string(block['name'])
                if cid in seen or not isinstance(block['input'], dict):
                    raise ValueError('invalid tool use')
                seen.add(cid); pending.add(cid)
                calls.append({'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(block['input'], ensure_ascii=False)}})
            elif kind == 'tool_result' and role == 'user':
                fields(block, {'type', 'tool_use_id', 'content'} | ({'cache_control', 'is_error'} if claude_code_no_cache else set()), {'type', 'tool_use_id', 'content'})
                if 'is_error' in block and type(block['is_error']) is not bool:
                    raise ValueError('invalid tool result error flag')
                if 'cache_control' in block and block['cache_control'] != {'type': 'ephemeral'}:
                    raise ValueError('unsupported cache control')
                cid, result = block['tool_use_id'], block['content']
                if claude_code_no_cache and isinstance(result, list) and len(result) == 1:
                    part = result[0]
                    text_fields(part, True)
                    if part['type'] != 'text' or not isinstance(part['text'], str):
                        raise ValueError('invalid tool result')
                    result = part['text']
                if not isinstance(cid, str) or cid not in pending or not isinstance(result, str):
                    raise ValueError('invalid tool result')
                if block.get('is_error') is True:
                    result = '[Tool execution failed]\n' + result
                pending.remove(cid)
                results.append({'role': 'tool', 'tool_call_id': cid, 'content': result})
            else:
                raise ValueError('unsupported block')
        if role == 'assistant' and results or role == 'user' and calls:
            raise ValueError('invalid block role')
        if results:
            if pending:
                raise ValueError('missing tool result')
            messages.extend(results)
            if texts:
                messages.append({'role': 'user', 'content': ''.join(texts)})
        else:
            if role == 'user' and pending:
                raise ValueError('missing tool result')
            message = {'role': role, 'content': ''.join(texts)}
            if calls:
                message['tool_calls'] = calls
            messages.append(message)
    if pending:
        raise ValueError('missing tool results')
    result = {'model': model, 'max_completion_tokens': n, 'stream': True, 'messages': messages}
    if converted:
        result['tools'] = converted
    return result


def events(model, text, calls):
    message = {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant',
               'model': model, 'content': [], 'stop_reason': None, 'stop_sequence': None,
               'usage': {'input_tokens': 0, 'output_tokens': 0}}
    yield {'type': 'message_start', 'message': message}
    index = 0
    if text:
        yield {'type': 'content_block_start', 'index': index, 'content_block': {'type': 'text', 'text': ''}}
        yield {'type': 'content_block_delta', 'index': index, 'delta': {'type': 'text_delta', 'text': text}}
        yield {'type': 'content_block_stop', 'index': index}
        index += 1
    for call in calls:
        fn = call['function']
        yield {'type': 'content_block_start', 'index': index, 'content_block': {'type': 'tool_use', 'id': call['id'], 'name': fn['name'], 'input': {}}}
        yield {'type': 'content_block_delta', 'index': index, 'delta': {'type': 'input_json_delta', 'partial_json': fn['arguments']}}
        yield {'type': 'content_block_stop', 'index': index}
        index += 1
    yield {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if calls else 'end_turn', 'stop_sequence': None}, 'usage': {'output_tokens': 0}}
    yield {'type': 'message_stop'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        stage = 'wire'
        try:
            if not valid_wire(self.path, self.headers.get_all('anthropic-beta', []), self.server.claude_code_no_cache):
                raise ValueError('invalid path or unsupported beta')
            stage = 'body'
            length = content_length(self.headers, MAX_BODY)
            raw = read_bounded(self.rfile, self.connection, length, MAX_BODY, 15)
            payload = unique_json(raw)
            stage = 'translation'
            request = translate_request(payload, self.server.claude_code_no_cache)
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OSError):
            try:
                print('kizuna-anthropic: request_rejected: ' + stage, file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass
            self.send_error(400, 'unsupported or invalid request')
            return
        try:
            text, calls, fallback = gateway_reply(self.server.gateway, request)
            if text and calls:
                raise ValueError('ambiguous text and tool ordering')
        except GatewayModelsUnavailable:
            self.send_error(424, 'requested model and configured fallback are unavailable')
            return
        except Exception as exc:
            self.server.uncertain = True
            stage = {GatewayHTTP4xx: 'http_4xx', GatewayHTTP503: 'http_503', GatewayHTTPError: 'gateway_error',
                     GatewayModelMismatch: 'model_mismatch', GatewayIncomplete: 'incomplete',
                     TimeoutError: 'timeout'}.get(type(exc), 'malformed_sse' if isinstance(exc, (ValueError, TypeError, KeyError, UnicodeError, RecursionError)) else 'gateway_error')
            self.server.last_failure = stage
            try:
                print('kizuna-anthropic: latched: ' + stage, file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass
            self.send_error(502, 'gateway failed or returned invalid stream')
            return
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            if self.server.claude_code_no_cache:
                self.send_header('Warning', '299 kizuna "Caching disabled; usage counters are synthetic zeros, not token accounting"')
                self.send_header('X-Kizuna-Compatibility', 'claude-code-no-cache; usage=unavailable')
            self.send_header('Connection', 'close')
            if fallback is not None:
                self.send_header(FALLBACK_HEADER, fallback)
            self.end_headers()
            for event in events(request['model'], text, calls):
                self.wfile.write(('event: ' + event['type'] + '\ndata: ' + json.dumps(event, ensure_ascii=False) + '\n\n').encode())
            self.wfile.flush()
        except OSError:
            pass


class Server(BaseServer):
    def __init__(self, address, gateway, claude_code_no_cache=False):
        super().__init__(address, gateway)
        self.claude_code_no_cache = claude_code_no_cache
        self.RequestHandlerClass = Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gateway', required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--claude-code-no-cache', action='store_true', help='opt in to Claude Code compatibility without caching or usage accounting')
    args = parser.parse_args()
    server = Server(('127.0.0.1', args.port), args.gateway, args.claude_code_no_cache)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
