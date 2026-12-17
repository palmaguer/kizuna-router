import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append((self.command, self.path, dict(self.headers), None))
        self.respond()

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.requests.append((self.command, self.path, dict(self.headers), json.loads(body)))
        self.respond()

    def respond(self):
        status, body, headers = self.server.response
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            if getattr(self.server, 'slow', False):
                import time
                for byte in body:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    time.sleep(0.04)
            else:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.requests = []
        self.server.response = (200, b'{}', {})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = 'http://127.0.0.1:%s/v1' % self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_discover_openai_exact_model_ids(self):
        from kizuna_router.inference.compatible import CompatibleClient
        self.server.response = (200, b'{"data":[{"id":"org/model:Q4"},{"id":"other"}]}', {})
        result = CompatibleClient('openai', self.endpoint).discover()
        self.assertEqual(result, ['org/model:Q4', 'other'])
        self.assertEqual(self.server.requests[0][1], '/v1/models')

    def test_openai_tool_roundtrip_and_policy(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        client = CompatibleClient('openai', self.endpoint)
        messages = [{'role': 'user', 'content': 'hi'}]
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'find', 'parameters': {'type': 'object'}}}]
        with self.assertRaises(CompatibleError):
            client.complete('exact:model', messages, tools=tools)
        self.assertEqual(self.server.requests, [])
        reply = {'model': 'exact:model', 'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{"x":1}'}}]}, 'finish_reason': 'tool_calls'}]}
        self.server.response = (200, json.dumps(reply).encode(), {})
        result = client.complete('exact:model', messages, tools=tools, manually_managed=True)
        self.assertEqual(result['tool_calls'][0]['function']['arguments'], '{"x":1}')
        method, path, headers, body = self.server.requests[0]
        self.assertEqual((method, path), ('POST', '/v1/chat/completions'))
        self.assertEqual(body['model'], 'exact:model')
        self.assertEqual(body['messages'], messages)
        self.assertEqual(body['tools'], tools)
        self.assertFalse(body['stream'])

    def test_anthropic_tool_roundtrip(self):
        from kizuna_router.inference.compatible import CompatibleClient
        client = CompatibleClient('anthropic', self.endpoint)
        messages = [{'role': 'system', 'content': 'system prompt'}, {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{"q":"x"}'}}]}, {'role': 'tool', 'tool_call_id': 'call1', 'content': 'found'}]
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'description': 'find', 'parameters': {'type': 'object'}}}]
        reply = {'model': 'm', 'content': [{'type': 'text', 'text': 'thinking'}, {'type': 'tool_use', 'id': 'call2', 'name': 'lookup', 'input': {'q': 'y'}}], 'stop_reason': 'tool_use'}
        self.server.response = (200, json.dumps(reply).encode(), {})
        result = client.complete('m', messages, tools=tools, manually_managed=True, max_tokens=100)
        method, path, headers, body = self.server.requests[0]
        self.assertEqual((method, path), ('POST', '/v1/messages'))
        self.assertEqual(headers['anthropic-version'], '2023-06-01')
        self.assertEqual(body['system'], 'system prompt')
        self.assertEqual(body['messages'][0]['content'][0], {'type': 'tool_use', 'id': 'call1', 'name': 'lookup', 'input': {'q': 'x'}})
        self.assertEqual(body['messages'][1]['content'][0], {'type': 'tool_result', 'tool_use_id': 'call1', 'content': 'found'})
        self.assertEqual(body['tools'][0], {'name': 'lookup', 'description': 'find', 'input_schema': {'type': 'object'}})
        self.assertEqual(result['content'], 'thinking')
        self.assertEqual(json.loads(result['tool_calls'][0]['function']['arguments']), {'q': 'y'})

    def test_rejects_untrusted_and_nonlocal_endpoints(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        for endpoint in ('http://example.com/v1', 'http://localhost.example.com/v1', 'http://user@localhost/v1', 'http://127.0.0.1:0/v1', 'http://127.0.0.1/v1?q=x', 'http://127.0.0.1/v1#x'):
            with self.subTest(endpoint=endpoint), self.assertRaises(CompatibleError):
                CompatibleClient('openai', endpoint)

    def test_bad_upstream_responses_fail_closed(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        client = CompatibleClient('openai', self.endpoint)
        replies = [(302, b'', {'Location': 'http://example.com/'}), (500, b'password', {}), (200, b'not json', {}), (200, b'{"data":[{"id":123}]}', {}), (200, b'x' * (1024 * 1024 + 1), {})]
        for response in replies:
            with self.subTest(response=response[0], length=len(response[1])):
                self.server.response = response
                with self.assertRaises(CompatibleError):
                    client.discover()
        self.assertEqual(len(self.server.requests), len(replies))

    def test_response_model_mismatch_and_bad_tool_arguments_rejected(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        client = CompatibleClient('openai', self.endpoint)
        for response in [
            {'model': 'other', 'choices': [{'message': {'role': 'assistant', 'content': 'wrong model'}, 'finish_reason': 'stop'}]},
            {'model': 'm', 'choices': [{'message': {'role': 'assistant', 'tool_calls': [{'id': 'x', 'type': 'function', 'function': {'name': 'f', 'arguments': 'invalid'}}]}, 'finish_reason': 'tool_calls'}]},
            {'model': 'm', 'choices': [{'message': {'role': 'assistant'}, 'finish_reason': 'stop'}]},
        ]:
            self.server.response = (200, json.dumps(response).encode(), {})
            with self.assertRaises(CompatibleError):
                client.complete('m', [{'role': 'user', 'content': 'x'}], manually_managed=True)

    def test_oversize_request_rejected_without_network(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        client = CompatibleClient('openai', self.endpoint)
        with self.assertRaises(CompatibleError):
            client.complete('m', [{'role': 'user', 'content': 'x' * (1024 * 1024)}], manually_managed=True)
        self.assertEqual(self.server.requests, [])

    def test_deadline_even_when_upstream_trickles_bytes(self):
        from kizuna_router.inference.compatible import CompatibleClient
        import time
        self.server.slow = True
        self.server.response = (200, b'{"data":[{"id":"long-model-name"}]}', {})
        start = time.monotonic()
        with self.assertRaises((ValueError, OSError)):
            CompatibleClient('openai', self.endpoint, timeout=0.15).discover()
        self.assertLess(time.monotonic() - start, 0.8)

    def test_anthropic_truncated_discovery_fails_closed(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        self.server.response = (200, b'{"data":[{"id":"m"}],"has_more":true,"last_id":"m"}', {})
        with self.assertRaises(CompatibleError):
            CompatibleClient('anthropic', self.endpoint).discover()

    def test_rejects_ambiguous_or_unadvertised_upstream_tool_calls(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        call = {'id': 'c', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}]
        block = {'type': 'tool_use', 'id': 'c', 'name': 'lookup', 'input': {}}
        cases = [
            ('openai', {'model': 'm', 'choices': [{'message': {'role': 'assistant', 'tool_calls': [call]}, 'finish_reason': reason}]}, tools)
            for reason in ('length', 'content_filter', 'stop')
        ] + [
            ('openai', {'model': 'm', 'choices': [{'message': {'role': 'assistant', 'tool_calls': [call]}, 'finish_reason': 'tool_calls'}]}, []),
            ('openai', {'model': 'm', 'choices': [{'message': {'role': 'assistant', 'content': 'text'}, 'finish_reason': 'tool_calls'}]}, tools),
            ('anthropic', {'model': 'm', 'content': [block], 'stop_reason': 'max_tokens'}, tools),
            ('anthropic', {'model': 'm', 'content': [block], 'stop_reason': 'end_turn'}, tools),
            ('anthropic', {'model': 'm', 'content': [block], 'stop_reason': 'tool_use'}, []),
            ('anthropic', {'model': 'm', 'content': [{'type': 'text', 'text': 'text'}], 'stop_reason': 'tool_use'}, tools),
        ]
        for provider, reply, advertised in cases:
            with self.subTest(provider=provider, reply=reply, advertised=advertised):
                self.server.response = (200, json.dumps(reply).encode(), {})
                with self.assertRaises(CompatibleError):
                    CompatibleClient(provider, self.endpoint).complete('m', [{'role': 'user', 'content': 'x'}], tools=advertised, manually_managed=True)

    def test_orphan_tool_results_are_rejected_before_sending(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        for provider in ('openai', 'anthropic'):
            with self.subTest(provider=provider):
                with self.assertRaises(CompatibleError):
                    CompatibleClient(provider, self.endpoint).complete('m', [{'role': 'tool', 'tool_call_id': 'missing', 'content': 'x'}], manually_managed=True)
        self.assertEqual(self.server.requests, [])

    def test_duplicate_returned_tool_ids_rejected(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        call = {'id': 'c', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}
        reply = {'model': 'm', 'choices': [{'message': {'role': 'assistant', 'tool_calls': [call, call]}, 'finish_reason': 'tool_calls'}]}
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}]
        self.server.response = (200, json.dumps(reply).encode(), {})
        with self.assertRaises(CompatibleError):
            CompatibleClient('openai', self.endpoint).complete('m', [{'role': 'user', 'content': 'x'}], tools=tools, manually_managed=True)

    def test_rejects_truncated_framing_even_if_json_is_complete(self):
        from kizuna_router.inference.compatible import CompatibleClient, CompatibleError
        body = b'{"data":[{"id":"m"}]}'
        self.server.response = (200, body, {'Content-Length': str(len(body) + 10)})
        with self.assertRaises(CompatibleError):
            CompatibleClient('openai', self.endpoint).discover()

    def test_anthropic_discovery_sends_version(self):
        from kizuna_router.inference.compatible import CompatibleClient
        self.server.response = (200, b'{"data":[{"id":"m/v1"}]}', {})
        self.assertEqual(CompatibleClient('anthropic', self.endpoint).discover(), ['m/v1'])
        self.assertEqual(self.server.requests[0][2]['anthropic-version'], '2023-06-01')
