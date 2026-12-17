"""Ollama inventory, residency and native chat protocol."""

import json
import uuid

from kizuna.http import MAX_REPLY, remaining_time, request, request_json, unique_json
from kizuna.runtime.backend import Failure, check_response

KEEP_ALIVE = '30m'


def native_messages(messages):
    translated = []
    call_names = {}
    for message in messages:
        item = dict(message)
        if 'tool_calls' in item:
            calls = []
            for call in item['tool_calls']:
                function = call['function']
                call_names[call['id']] = function['name']
                calls.append({'function': {'name': function['name'],
                                           'arguments': unique_json(function['arguments'])}})
            item['tool_calls'] = calls
        if item['role'] == 'tool':
            item['tool_name'] = call_names.pop(item.pop('tool_call_id'))
        translated.append(item)
    return translated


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


class Ollama:
    identity_kind = 'digest'
    supports_think_option = True

    def __init__(self, base='http://127.0.0.1:11434'):
        self.base = base

    def request(self, path, payload=None):
        return request_json(self.base, path, payload, timeout=5 if payload is None else 600)

    def inventory(self, endpoint):
        items = self.request(endpoint).get('models')
        if not isinstance(items, list):
            raise Failure(f'Ollama {endpoint}: missing model list')
        result = {}
        for item in items:
            if not isinstance(item, dict):
                raise Failure(f'Ollama {endpoint}: invalid inventory row')
            tag, digest = item.get('model'), item.get('digest')
            context = item.get('context_length')
            if (not isinstance(tag, str) or not tag or tag in result or
                    not isinstance(digest, str) or not digest or
                    (endpoint == '/api/ps' and type(context) is not int)):
                raise Failure(f'Ollama {endpoint}: missing or ambiguous model identity/context')
            result[tag] = (digest, context) if endpoint == '/api/ps' else digest
        return result

    def tags(self):
        return self.inventory('/api/tags')

    def resident(self):
        return self.inventory('/api/ps')

    def set_resident(self, model, *, load):
        payload = {'model': model.tag, 'prompt': '', 'stream': False,
                   'keep_alive': KEEP_ALIVE if load else 0}
        if load:
            payload['options'] = {'num_ctx': model.context}
        return self.request('/api/generate', payload)

    @staticmethod
    def chat_payload(model, messages, tools, limit, stream=False):
        payload = {'model': model.tag, 'messages': native_messages(messages), 'stream': stream,
                   'keep_alive': KEEP_ALIVE, 'options': {'num_ctx': model.context}}
        if limit is not None:
            payload['options']['num_predict'] = limit
        if tools:
            payload['tools'] = tools
        return payload

    @staticmethod
    def assistant_message(reply):
        message = reply.get('message')
        if (not isinstance(message, dict) or message.get('role') != 'assistant'
                or not isinstance(message.get('content'), str)):
            raise Failure('invalid upstream message')
        return message

    @staticmethod
    def finish_reason(reply, has_calls):
        reason = reply.get('done_reason') or 'stop'
        if reason not in ('stop', 'length'):
            raise Failure('unknown finish reason')
        return 'tool_calls' if has_calls and reason == 'stop' else reason

    def chat(self, model, messages, think):
        payload = self.chat_payload(model, messages, [], 4096)
        if think is not None:
            payload['think'] = think
        return self.request('/api/chat', payload)

    def complete(self, model, messages, tools, limit=None):
        reply = self.request('/api/chat', self.chat_payload(model, messages, tools, limit))
        check_response(reply, model)
        calls = translated_calls(self.assistant_message(reply))
        return reply, calls, self.finish_reason(reply, calls)

    def stream(self, model, messages, tools, emit, limit=None):
        payload = self.chat_payload(model, messages, tools, limit, stream=True)
        total = call_index = 0
        with request(self.base, '/api/chat', payload) as (response, sock, deadline):
            while True:
                sock.settimeout(remaining_time(deadline))
                line = response.readline(MAX_REPLY + 1 - total)
                total += len(line)
                if not line or total > MAX_REPLY or not line.endswith(b'\n'):
                    raise Failure('incomplete upstream stream')
                event = unique_json(line)
                if (not isinstance(event, dict) or event.get('model') != model.tag
                        or type(event.get('done')) is not bool):
                    raise Failure('invalid upstream event')
                message = self.assistant_message(event)
                if message['content']:
                    emit({'content': message['content']})
                for call in translated_calls(message):
                    call['index'] = call_index
                    emit({'tool_calls': [call]})
                    call_index += 1
                if event['done']:
                    return self.finish_reason(event, call_index), event
