"""Local-only clients for OpenAI and Anthropic compatible endpoints.

Discovery does not prove identity or capabilities. Generic APIs cannot enforce
residency; callers must explicitly opt into manual lifecycle management.
"""
import http.client
import ipaddress
import json
import socket
import threading
import time
from urllib.parse import urlsplit


class CompatibleError(ValueError):
    """Invalid request, unsafe endpoint, or untrusted upstream response."""


class CompatibleClient:
    def __init__(self, provider, endpoint, timeout=10):
        if provider not in ('openai', 'anthropic'):
            raise CompatibleError('unsupported provider')
        try:
            parts = urlsplit(endpoint)
            host, port = parts.hostname, parts.port
            if host == 'localhost':
                host = '127.0.0.1'
            local = ipaddress.ip_address(host).is_loopback
        except (TypeError, ValueError):
            raise CompatibleError('endpoint must use a loopback address')
        if (not local or parts.scheme not in ('http', 'https') or port == 0
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment):
            raise CompatibleError('unsafe endpoint')
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
            raise CompatibleError('invalid timeout')
        self.provider, self.parts, self.host, self.timeout = provider, parts, host, timeout

    def _request(self, method, suffix, payload=None):
        headers = {'Accept': 'application/json'}
        if self.provider == 'anthropic':
            headers['anthropic-version'] = '2023-06-01'
        body = None
        if payload is not None:
            body = json.dumps(payload, allow_nan=False).encode('utf-8')
            if len(body) > 1024 * 1024:
                raise CompatibleError('request too large')
            headers['Content-Type'] = 'application/json'
        cls = http.client.HTTPSConnection if self.parts.scheme == 'https' else http.client.HTTPConnection
        conn = cls(self.host, self.parts.port, timeout=self.timeout)
        started = time.monotonic()
        timer = None
        expired = threading.Event()
        try:
            conn.connect()
            remaining = self.timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise CompatibleError('upstream deadline exceeded')
            sock = conn.sock
            def interrupt():
                expired.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(remaining, interrupt)
            timer.daemon = True
            timer.start()
            conn.request(method, self.parts.path.rstrip('/') + suffix, body, headers)
            response = conn.getresponse()
            if response.status != 200:
                raise CompatibleError('upstream HTTP %d' % response.status)
            data = response.read(1024 * 1024 + 1)
            if response.length is not None and response.length != 0 and len(data) <= 1024 * 1024:
                raise CompatibleError('truncated upstream response')
            if expired.is_set() or time.monotonic() - started >= self.timeout:
                raise CompatibleError('upstream deadline exceeded')
            if len(data) > 1024 * 1024:
                raise CompatibleError('response too large')
            try:
                return json.loads(data)
            except (ValueError, UnicodeDecodeError) as exc:
                raise CompatibleError('invalid upstream JSON') from exc
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    def discover(self):
        result = self._request('GET', '/models')
        if (not isinstance(result, dict) or not isinstance(result.get('data'), list)
                or any(not isinstance(item, dict) or not isinstance(item.get('id'), str)
                       or not item['id'] for item in result['data'])):
            raise CompatibleError('invalid model list')
        if self.provider == 'anthropic' and result.get('has_more') is not None:
            if type(result['has_more']) is not bool or result['has_more']:
                raise CompatibleError('incomplete or invalid model list pagination')
        return [item['id'] for item in result['data']]

    def complete(self, model, messages, tools=None, max_tokens=1024, manually_managed=False):
        """Return an OpenAI-style assistant message; lifecycle is caller-managed.

        Messages and tools use the OpenAI chat schema. Streaming, multimodal
        input, and arbitrary provider-specific options are deliberately unsupported.
        """
        if manually_managed is not True:
            raise CompatibleError('inference requires explicit manually_managed=True; residency is not enforced')
        if not isinstance(model, str) or not model.strip():
            raise CompatibleError('model ID required')
        if type(max_tokens) is not int or not 1 <= max_tokens <= 32768:
            raise CompatibleError('invalid max_tokens')
        if not isinstance(messages, list) or not messages:
            raise CompatibleError('messages required')
        if tools is None:
            tools = []
        if not isinstance(tools, list):
            raise CompatibleError('tools must be a list')
        for tool in tools:
            if (not isinstance(tool, dict) or tool.get('type') != 'function'
                    or not isinstance(tool.get('function'), dict)):
                raise CompatibleError('invalid tool')
            f = tool['function']
            if not isinstance(f.get('name'), str) or not f['name'] or not isinstance(f.get('parameters'), dict):
                raise CompatibleError('invalid tool schema')
            if 'description' in f and not isinstance(f['description'], str):
                raise CompatibleError('invalid tool description')
        pending = set()
        for msg in messages:
            if not isinstance(msg, dict) or msg.get('role') not in ('system', 'user', 'assistant', 'tool'):
                raise CompatibleError('invalid message')
            content = msg.get('content')
            if content is not None and not isinstance(content, str):
                raise CompatibleError('only text messages are supported')
            if msg['role'] != 'assistant' and not isinstance(content, str):
                raise CompatibleError('message content required')
            if msg['role'] == 'tool' and (not isinstance(msg.get('tool_call_id'), str) or not msg['tool_call_id']):
                raise CompatibleError('tool call ID required')
            calls = msg.get('tool_calls', [])
            if not isinstance(calls, list) or (calls and msg['role'] != 'assistant'):
                raise CompatibleError('invalid tool calls')
            for call in calls:
                self._validate_call(call)
            if msg['role'] == 'tool':
                if msg['tool_call_id'] not in pending:
                    raise CompatibleError('orphan or duplicate tool result')
                pending.remove(msg['tool_call_id'])
            else:
                if pending:
                    raise CompatibleError('missing tool results')
                ids = [call['id'] for call in calls]
                if len(set(ids)) != len(ids):
                    raise CompatibleError('duplicate tool call ID')
                pending.update(ids)
        if pending:
            raise CompatibleError('missing tool results')
        if self.provider == 'openai':
            payload = {'model': model, 'messages': messages, 'max_tokens': max_tokens, 'stream': False}
            if tools:
                payload['tools'] = tools
            result = self._request('POST', '/chat/completions', payload)
            try:
                if result['model'] != model:
                    raise CompatibleError('upstream model mismatch')
                choice = result['choices'][0]
                message = choice['message']
                if choice['finish_reason'] not in ('stop', 'tool_calls', 'length', 'content_filter'):
                    raise CompatibleError('invalid finish reason')
                if message['role'] != 'assistant' or (message.get('content') is not None and not isinstance(message['content'], str)):
                    raise CompatibleError('invalid assistant message')
                calls = message.get('tool_calls', [])
                if not isinstance(calls, list):
                    raise CompatibleError('invalid tool calls')
                if not message.get('content') and not calls:
                    raise CompatibleError('empty assistant message')
                for call in calls:
                    self._validate_call(call)
                self._validate_result_calls(calls, choice['finish_reason'], tools)
                return {'role': 'assistant', 'content': message.get('content'), 'tool_calls': calls, 'finish_reason': choice['finish_reason']}
            except (KeyError, IndexError, TypeError) as exc:
                raise CompatibleError('invalid upstream response') from exc
        return self._anthropic_complete(model, messages, tools, max_tokens)

    @staticmethod
    def _validate_result_calls(calls, reason, tools):
        if bool(calls) != (reason == 'tool_calls'):
            raise CompatibleError('tool calls inconsistent with finish reason')
        if len({call['id'] for call in calls}) != len(calls):
            raise CompatibleError('duplicate tool call ID')
        names = {tool['function']['name'] for tool in tools}
        if any(call['function']['name'] not in names for call in calls):
            raise CompatibleError('unadvertised tool call')

    @staticmethod
    def _validate_call(call):
        try:
            if (not isinstance(call, dict) or call['type'] != 'function' or not isinstance(call['id'], str)
                    or not call['id'] or not isinstance(call['function']['name'], str)
                    or not call['function']['name'] or not isinstance(call['function']['arguments'], str)
                    or not isinstance(json.loads(call['function']['arguments']), dict)):
                raise CompatibleError('invalid tool call')
        except (KeyError, TypeError, ValueError) as exc:
            raise CompatibleError('invalid tool call') from exc

    def _anthropic_complete(self, model, messages, tools, max_tokens):
        converted, systems = [], []
        for msg in messages:
            role = msg['role']
            if role == 'system':
                if converted:
                    raise CompatibleError('system messages must precede conversation')
                systems.append(msg['content'])
                continue
            if role == 'tool':
                role = 'user'
                blocks = [{'type': 'tool_result', 'tool_use_id': msg['tool_call_id'], 'content': msg['content']}]
            else:
                blocks = []
                if msg.get('content') is not None:
                    blocks.append({'type': 'text', 'text': msg['content']})
                for call in msg.get('tool_calls', []):
                    blocks.append({'type': 'tool_use', 'id': call['id'], 'name': call['function']['name'], 'input': json.loads(call['function']['arguments'])})
                if not blocks:
                    raise CompatibleError('empty message')
            if converted and converted[-1]['role'] == role:
                converted[-1]['content'].extend(blocks)
            else:
                converted.append({'role': role, 'content': blocks})
        if not converted:
            raise CompatibleError('conversation required')
        payload = {'model': model, 'messages': converted, 'max_tokens': max_tokens, 'stream': False}
        if systems:
            payload['system'] = '\n\n'.join(systems)
        if tools:
            payload['tools'] = []
            for tool in tools:
                f = tool['function']
                entry = {'name': f['name'], 'input_schema': f['parameters']}
                if 'description' in f:
                    entry['description'] = f['description']
                payload['tools'].append(entry)
        result = self._request('POST', '/messages', payload)
        try:
            if result['model'] != model:
                raise CompatibleError('upstream model mismatch')
            reasons = {'end_turn': 'stop', 'tool_use': 'tool_calls', 'max_tokens': 'length', 'stop_sequence': 'stop'}
            reason = reasons[result['stop_reason']]
            blocks = result['content']
            if not isinstance(blocks, list) or not blocks:
                raise CompatibleError('invalid content blocks')
            text, calls = [], []
            for block in blocks:
                if block['type'] == 'text' and isinstance(block['text'], str):
                    text.append(block['text'])
                elif block['type'] == 'tool_use' and isinstance(block['input'], dict):
                    call = {'id': block['id'], 'type': 'function', 'function': {'name': block['name'], 'arguments': json.dumps(block['input'], ensure_ascii=False, allow_nan=False)}}
                    self._validate_call(call)
                    calls.append(call)
                else:
                    raise CompatibleError('unknown content block')
            self._validate_result_calls(calls, reason, tools)
            return {'role': 'assistant', 'content': ''.join(text) if text else None, 'tool_calls': calls, 'finish_reason': reason}
        except (KeyError, IndexError, TypeError) as exc:
            raise CompatibleError('invalid upstream response') from exc
