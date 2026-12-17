import json
import unittest
import threading
import http.client
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kizuna.gateway.responses import translate_request, Server, endpoint


class RequestTests(unittest.TestCase):
    def test_captured_custom_patch_becomes_explicit_function(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        result = translate_request({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}], 'tools': [tool]})
        fn = result['tools'][0]['function']
        self.assertEqual(fn['name'], 'apply_patch')
        self.assertEqual(fn['parameters'], {'type': 'object', 'properties': {'input': {'type': 'string'}}, 'required': ['input'], 'additionalProperties': False})

    def test_unrecognized_custom_metadata_fails_closed(self):
        from pathlib import Path
        import copy
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        variants = []
        for key, value in [('name', 'other'), ('description', 'misleading'), ('extra', True)]:
            bad = copy.deepcopy(tool); bad[key] = value; variants.append(bad)
        for key, value in [('type', 'text'), ('syntax', 'regex'), ('definition', tool['format']['definition'] + ' '), ('extra', True)]:
            bad = copy.deepcopy(tool); bad['format'][key] = value; variants.append(bad)
        for bad in variants:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                translate_request({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}], 'tools': [bad]})

    def test_custom_history_requires_matched_output_type_and_declared_tool(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        call = {'type': 'custom_tool_call', 'call_id': 'c', 'name': 'apply_patch', 'input': '*** Begin Patch\n*** Delete File: x\n*** End Patch\n'}
        base = {'model': 'm', 'stream': True, 'input': [call, {'type': 'function_call_output', 'call_id': 'c', 'output': 'error'}], 'tools': [tool]}
        with self.assertRaises(ValueError): translate_request(base)
        base['input'][1]['type'] = 'custom_tool_call_output'
        self.assertEqual(translate_request(base)['messages'][-1]['content'], 'error')
        base['tools'] = []
        with self.assertRaises(ValueError): translate_request(base)


    def test_invalid_patch_history_is_rejected(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        for patch in ('not a patch', '*** Begin Patch\n*** Delete File: ../secret\n*** End Patch\n'):
            call = {'type': 'custom_tool_call', 'call_id': 'c', 'name': 'apply_patch', 'input': patch}
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                translate_request({'model': 'm', 'stream': True, 'input': [call, {'type': 'custom_tool_call_output', 'call_id': 'c', 'output': 'ok'}], 'tools': [tool]})

    def test_custom_tool_cannot_be_spoofed_as_function_history(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        payload = {'model': 'm', 'stream': True, 'tools': [tool], 'input': [
            {'type': 'function_call', 'call_id': 'c', 'name': 'apply_patch', 'arguments': '{"input":"bad"}'},
            {'type': 'function_call_output', 'call_id': 'c', 'output': 'ok'}]}
        with self.assertRaises(ValueError): translate_request(payload)

    def test_patch_subset_edges(self):
        from kizuna.gateway.responses import validate_patch
        valid = [
            '*** Begin Patch\n*** Add File: dir/a\n+\n+text\n*** End Patch',
            '*** Begin Patch\n*** Delete File: a\n*** End Patch\n',
            '*** Begin Patch\n*** Update File: a\n*** Move to: dir/b\n@@ context\n old\n-new\n+new\n*** End of File\n*** End Patch\n',
            '*** Begin Patch\n*** Update File: a\n+x\n*** Delete File: b\n*** End Patch\n',
        ]
        invalid = [
            '', '*** Begin Patch\n*** End Patch\n',
            '*** Begin Patch\n*** Add File: a\n*** End Patch\n',
            '*** Begin Patch\n*** Update File: a\n@@\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: /tmp/a\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: a/../b\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: a//b\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: a\\b\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: C:/a\n*** End Patch\n',
            '*** Begin Patch\n*** Delete File: a\tb\n*** End Patch\n',
            '*** Begin Patch\r\n*** Delete File: a\r\n*** End Patch\r\n',
            '*** Begin Patch\n*** Add File: a\n+x\x00\n*** End Patch\n',
            '*** Begin Patch\n*** Add File: a\n+x\n*** End Patch\nextra',
            '*** Begin Patch\n*** Add File: a\n+' + 'x' * (256 * 1024) + '\n*** End Patch\n',
        ]
        for patch in valid:
            with self.subTest(valid=patch): validate_patch(patch)
        for patch in invalid:
            with self.subTest(invalid=patch[:100]), self.assertRaises(ValueError): validate_patch(patch)

    def test_text_request_is_translated_without_model_rewrite(self):
        result = translate_request({'model': 'fake-model', 'stream': True,
                                    'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'hello'}]}]})
        self.assertEqual(result, {'model': 'fake-model', 'stream': True,
                                  'messages': [{'role': 'user', 'content': 'hello'}]})

    def test_empty_reasoning_object_preserves_backend_defaults(self):
        base = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]}
        self.assertEqual(translate_request(dict(base, reasoning={})), translate_request(base))
        for effort in ('none', 'low', 'medium', 'high'):
            with self.assertRaises(ValueError):
                translate_request(dict(base, reasoning={'effort': effort}))

    def test_unknown_fields_and_unresolved_calls_rejected(self):
        for payload in [
            {'model': 'm', 'stream': True, 'input': [], 'temperature': 1},
            {'model': 'm', 'stream': True, 'input': [{'type': 'function_call_output', 'call_id': 'x', 'output': 'hi'}]},
        ]:
            with self.assertRaises(ValueError):
                translate_request(payload)

    def test_namespaced_tools_are_translated_without_collision(self):
        request = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}],
                   'tools': [{'type': 'namespace', 'name': 'ns', 'description': 'group', 'tools': [
                       {'type': 'function', 'name': 'run', 'parameters': {'type': 'object'}, 'strict': False}]}]}
        result = translate_request(request)
        self.assertEqual(result['tools'][0]['function']['name'], 'ns__run')

    def test_call_after_partial_outputs_rejected(self):
        call = lambda cid: {'type': 'function_call', 'name': 'run', 'call_id': cid, 'arguments': '{}'}
        payload = {'model': 'm', 'stream': True, 'input': [call('a'), call('b'),
                   {'type': 'function_call_output', 'call_id': 'a', 'output': 'done'}, call('c')]}
        with self.assertRaises(ValueError):
            translate_request(payload)

    def test_call_round_trip(self):
        payload = {'model': 'm', 'stream': True, 'input': [
            {'type': 'function_call', 'name': 'run', 'call_id': 'c1', 'arguments': '{"x":1}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'done'}]}
        messages = translate_request(payload)['messages']
        self.assertEqual(messages[0]['tool_calls'][0]['id'], 'c1')
        self.assertEqual(messages[1], {'role': 'tool', 'tool_call_id': 'c1', 'content': 'done'})


class FakeGateway(BaseHTTPRequestHandler):
    requests = []
    incomplete = False
    tool = False
    extra_field = False
    gate = None
    entered = None
    tool_name = 'run'

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.requests.append((self.path, body))
        if self.gate:
            self.entered.set()
            self.gate.wait(2)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Connection', 'close')
        self.end_headers()
        delta = {'content': 'local result'}
        if self.tool:
            delta = {'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function',
                                     'function': {'name': self.tool_name, 'arguments': getattr(self, 'arguments', '{"x":1}')}}]}
        for part, finish in [(delta, None), ({}, 'tool_calls' if self.tool else 'stop')]:
            chunk = {'model': body['model'], 'object': 'chat.completion.chunk',
                     'choices': [{'index': 0, 'delta': part, 'finish_reason': finish}]}
            if self.extra_field:
                chunk['unexpected'] = True
            self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
        if not self.incomplete:
            self.wfile.write(b'data: [DONE]\n\n')


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        FakeGateway.requests = []
        FakeGateway.incomplete = False
        FakeGateway.tool = False
        FakeGateway.extra_field = False
        FakeGateway.gate = None
        FakeGateway.entered = None
        FakeGateway.tool_name = 'run'
        FakeGateway.arguments = '{"x":1}'
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), FakeGateway)
        self.bridge = Server(('127.0.0.1', 0), 'http://127.0.0.1:%d/v1' % self.gateway.server_port)
        for server in (self.gateway, self.bridge):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def tearDown(self):
        for server in (self.bridge, self.gateway):
            server.shutdown()
            server.server_close()

    def post(self, body):
        conn = http.client.HTTPConnection('127.0.0.1', self.bridge.server_port, timeout=5)
        conn.request('POST', '/v1/responses', json.dumps(body), {'Content-Type': 'application/json'})
        response = conn.getresponse()
        status, data = response.status, response.read().decode()
        conn.close()
        return status, data

    def admission_status(self):
        # Busy or latched bridges reject the connection before reading HTTP.
        with socket.create_connection(self.bridge.server_address, timeout=5) as conn:
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                return response.status

    def test_fake_gateway_text_and_tool_roundtrip(self):
        FakeGateway.tool = True
        request = {'model': 'exact-tag', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}],
                   'tools': [{'type': 'function', 'name': 'run', 'parameters': {'type': 'object'}}]}
        status, data = self.post(request)
        self.assertEqual(status, 200)
        items = [json.loads(line[6:]) for line in data.splitlines() if line.startswith('data: ')]
        call = items[-1]['response']['output'][0]
        self.assertEqual((call['name'], call['call_id']), ('run', 'call_1'))
        request['input'] += [call, {'type': 'function_call_output', 'call_id': 'call_1', 'output': 'done'}]
        FakeGateway.tool = False
        status, data = self.post(request)
        self.assertEqual(status, 200)
        self.assertIn('local result', data)
        self.assertEqual(FakeGateway.requests[-1][0], '/v1/chat/completions')
        self.assertEqual(FakeGateway.requests[-1][1]['model'], 'exact-tag')
        self.assertEqual(FakeGateway.requests[-1][1]['messages'][-1]['content'], 'done')

    def test_custom_patch_roundtrip_preserves_input(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        patch = '*** Begin Patch\n*** Add File: x\n+á\\z\n*** End Patch\n'
        FakeGateway.tool = True
        FakeGateway.tool_name = 'apply_patch'
        FakeGateway.arguments = json.dumps({'input': patch})
        request = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}], 'tools': [tool]}
        status, data = self.post(request)
        self.assertEqual(status, 200)
        call = [json.loads(line[6:]) for line in data.splitlines() if line.startswith('data: ')][-1]['response']['output'][0]
        self.assertEqual(call['type'], 'custom_tool_call')
        self.assertEqual(call['input'], patch)
        request['input'] += [call, {'type': 'custom_tool_call_output', 'call_id': call['call_id'], 'output': 'ok'}]
        FakeGateway.tool = False
        self.assertEqual(self.post(request)[0], 200)
        args = FakeGateway.requests[-1][1]['messages'][-2]['tool_calls'][0]['function']['arguments']
        self.assertEqual(json.loads(args), {'input': patch})

    def test_invalid_patch_result_never_emits_call(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        FakeGateway.tool = True
        FakeGateway.tool_name = 'apply_patch'
        for patch in ('bad', '*** Begin Patch\n*** Delete File: ../secret\n*** End Patch\n'):
            with self.subTest(patch=patch):
                self.bridge.uncertain = False
                FakeGateway.arguments = json.dumps({'input': patch})
                status, data = self.post({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}], 'tools': [tool]})
                self.assertEqual(status, 502)
                self.assertNotIn('custom_tool_call', data)
                self.assertTrue(self.bridge.uncertain)

    def test_invalid_custom_result_fails_before_response(self):
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        FakeGateway.tool = True
        FakeGateway.tool_name = 'apply_patch'
        for arguments in ('{"input":"a","input":"b"}', '{}', '{"input":null}',
                          '{"input":42}', '{"input":"a","extra":1}', '[]', 'not json'):
            with self.subTest(arguments=arguments):
                self.bridge.uncertain = False
                FakeGateway.arguments = arguments
                status, data = self.post({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}], 'tools': [tool]})
                self.assertEqual(status, 502)
                self.assertTrue(self.bridge.uncertain)
                self.assertNotIn('response.completed', data)

    def test_codex_namespaced_tool_roundtrip(self):
        FakeGateway.tool = True
        FakeGateway.tool_name = 'functions__shell'
        body = {'model': 'exact-tag', 'stream': True, 'store': False,
                'instructions': 'Follow instructions', 'parallel_tool_calls': False,
                'reasoning': {'summary': 'auto'}, 'include': ['reasoning.encrypted_content'],
                'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'hello'}]}],
                'tools': [{'type': 'namespace', 'name': 'functions', 'description': 'tools',
                           'tools': [{'type': 'function', 'name': 'shell', 'strict': False,
                                      'parameters': {'type': 'object'}}]}]}
        status, data = self.post(body)
        self.assertEqual(status, 200)
        events = [json.loads(line[6:]) for line in data.splitlines() if line.startswith('data: ')]
        call = events[-1]['response']['output'][0]
        self.assertEqual((call['namespace'], call['name']), ('functions', 'shell'))
        body['input'] += [call, {'type': 'function_call_output', 'call_id': call['call_id'], 'output': 'done'}]
        FakeGateway.tool = False
        self.assertEqual(self.post(body)[0], 200)
        self.assertEqual(FakeGateway.requests[-1][1]['messages'][-2]['tool_calls'][0]['function']['name'], 'functions__shell')

    def test_failure_diagnostics_are_stage_only_and_preserve_latch(self):
        import contextlib
        import io
        from pathlib import Path
        tool = json.loads((Path(__file__).parent / 'fixtures/codex_apply_patch_01774.json').read_text())
        FakeGateway.tool = True
        FakeGateway.tool_name = 'apply_patch'
        FakeGateway.arguments = json.dumps({'input': 'SECRET_PROMPT_NOT_A_PATCH'})
        body = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'SECRET_PROMPT'}], 'tools': [tool]}
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            status, data = self.post(body)
        self.assertEqual(status, 502)
        self.assertEqual(self.bridge.last_failure, 'custom_call_validation')
        self.assertEqual(log.getvalue(), 'kizuna-responses: latched: custom_call_validation\n')
        self.assertNotIn('SECRET', data)
        self.assertEqual(self.admission_status(), 503)
        self.assertEqual(len(FakeGateway.requests), 1)

    def test_uncertain_upstream_blocks_subsequent_requests(self):
        FakeGateway.incomplete = True
        body = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]}
        self.assertEqual(self.post(body)[0], 502)
        self.assertEqual(self.bridge.last_failure, 'gateway_or_stream')
        FakeGateway.incomplete = False
        self.assertEqual(self.admission_status(), 503)
        self.assertEqual(len(FakeGateway.requests), 1)

    def test_undeclared_tool_cannot_be_completed(self):
        FakeGateway.tool = True
        body = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]}
        status, data = self.post(body)
        self.assertEqual(status, 502)
        self.assertNotIn('response.completed', data)

    def test_concurrent_request_rejected_before_upstream(self):
        FakeGateway.gate, FakeGateway.entered = threading.Event(), threading.Event()
        body = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]}
        results = []
        worker = threading.Thread(target=lambda: results.append(self.post(body)))
        worker.start()
        try:
            self.assertTrue(FakeGateway.entered.wait(2))
            self.assertEqual(self.admission_status(), 503)
            self.assertEqual(len(FakeGateway.requests), 1)
        finally:
            FakeGateway.gate.set()
            worker.join(5)
        self.assertEqual(results[0][0], 200)

    def test_unknown_upstream_fields_fail_closed(self):
        FakeGateway.extra_field = True
        status, data = self.post({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(status, 502)
        self.assertNotIn('response.completed', data)

    def test_incomplete_tool_stream_never_emits_completed_call(self):
        FakeGateway.tool = True
        FakeGateway.incomplete = True
        body = {'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}],
                'tools': [{'type': 'function', 'name': 'run', 'parameters': {'type': 'object'}}]}
        status, data = self.post(body)
        self.assertEqual(status, 502)
        self.assertNotIn('response.output_item.done', data)
        self.assertNotIn('response.completed', data)

    def test_incomplete_gateway_stream_fails_closed(self):
        FakeGateway.incomplete = True
        status, data = self.post({'model': 'm', 'stream': True, 'input': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(status, 502)
        self.assertNotIn('response.completed', data)

    def test_rejects_nonlocal_and_ollama_endpoints(self):
        for url in ('http://localhost:123/v1', 'http://8.8.8.8:123/v1', 'http://127.0.0.1:11434/v1', 'http://127.0.0.1:123/v1?x=1'):
            with self.assertRaises(ValueError):
                endpoint(url)


if __name__ == '__main__':
    unittest.main()
