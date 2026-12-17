import http.client
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kizuna_router.gateway import anthropic as bridge


class FakeGateway(BaseHTTPRequestHandler):
    requests = []
    wrong_model = False
    response_override = None
    entered = None
    release = None
    def log_message(self, *args):
        pass
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.requests.append(request)
        if self.response_override is not None:
            status, data = self.response_override
            self.send_response(status); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            self.wfile.write(data)
            return
        if self.entered is not None:
            self.entered.set()
            self.release.wait(5)
        model = 'wrong' if self.wrong_model else request['model']
        call = {'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{"file_path":"x"}'}}
        chunks = [{'object':'chat.completion.chunk','model':model,'choices':[{'index':0,'delta':{'tool_calls':[call]},'finish_reason':None}]},
                  {'object':'chat.completion.chunk','model':model,'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls'}]}]
        data = ''.join('data: '+json.dumps(c)+'\n\n' for c in chunks) + 'data: [DONE]\n\n'
        self.send_response(200); self.send_header('Content-Type','text/event-stream'); self.end_headers(); self.wfile.write(data.encode())


class HttpTests(unittest.TestCase):
    def setUp(self):
        FakeGateway.requests = []; FakeGateway.wrong_model = False; FakeGateway.response_override = None
        FakeGateway.entered = FakeGateway.release = None
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), FakeGateway)
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.bridge = bridge.Server(('127.0.0.1', 0), 'http://127.0.0.1:%d/v1' % self.gateway.server_port)
        threading.Thread(target=self.bridge.serve_forever, daemon=True).start()
    def tearDown(self):
        self.bridge.shutdown(); self.bridge.server_close(); self.gateway.shutdown(); self.gateway.server_close()
    def post(self, payload):
        conn = http.client.HTTPConnection('127.0.0.1', self.bridge.server_port, timeout=5)
        try:
            conn.request('POST', '/v1/messages', json.dumps(payload), {'Content-Type':'application/json'})
            response = conn.getresponse(); body = response.read(); status = response.status
            return status, body
        finally:
            conn.close()
    def assert_busy(self, payload):
        # Rejection happens at accept(), before HTTP parsing. A client sending
        # a body can see a reset/broken pipe instead of the early 503.
        with socket.create_connection(('127.0.0.1', self.bridge.server_port), timeout=5) as sock:
            response = http.client.HTTPResponse(sock)
            response.begin()
            self.assertEqual(response.status, 503)
            self.assertEqual(response.getheader('Connection'), 'close')
            self.assertEqual(response.read(), b'')
            response.close()
        try:
            status, body = self.post(payload)
        except (ConnectionResetError, BrokenPipeError):
            return
        self.assertEqual((status, body), (503, b''))

    def request(self):
        return {'model':'heavy:local','stream':True,'max_tokens':40,'messages':[{'role':'user','content':'read'}], 'tools':[{'name':'Read','input_schema':{'type':'object'}}]}
    def test_tool_call_sse(self):
        status, body = self.post(self.request())
        self.assertEqual(status, 200)
        self.assertIn(b'input_json_delta', body)
        self.assertIn(b'tool_use', body)
        self.assertEqual(FakeGateway.requests[0]['model'], 'heavy:local')
    def test_latched_server_rejects_before_request_body(self):
        self.bridge.uncertain = True
        request = self.request()
        request['messages'][0]['content'] = 'x' * (bridge.MAX_BODY + 1)
        self.assert_busy(request)
        self.assertEqual(FakeGateway.requests, [])

    def test_wrong_model_latches(self):
        from contextlib import redirect_stderr
        from io import StringIO
        FakeGateway.wrong_model = True
        log = StringIO()
        with redirect_stderr(log):
            self.assertEqual(self.post(self.request())[0], 502)
            self.assert_busy(self.request())
        self.assertIn('model_mismatch', log.getvalue())
        self.assertIn('latched', log.getvalue())
        self.assertNotIn('heavy:local', log.getvalue())
        self.assertEqual(len(FakeGateway.requests), 1)
    def test_safe_failure_stages_and_no_leaks(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        cases = [(401, b'secret-body', 'http_4xx'), (503, b'secret-body', 'http_503'),
                 (200, b'data: secret-body\n\n', 'malformed_sse'),
                 (200, b'data: [DONE]\n\n', 'incomplete'),
                 (500, b'secret-body', 'gateway_error')]
        for status, body, label in cases:
            with self.subTest(label=label):
                self.bridge.uncertain = False
                FakeGateway.response_override = (status, body)
                log = StringIO()
                request = self.request(); request['messages'][0]['content'] = 'secret-prompt'
                with redirect_stderr(log):
                    result, output = self.post(request)
                    self.assert_busy(request)
                self.assertEqual(result, 502)
                self.assertEqual(log.getvalue(), 'kizuna-anthropic: latched: ' + label + '\n')
                self.assertNotIn(b'secret', output)
        for exc, label in [(TimeoutError('secret-exception'), 'timeout'), (RuntimeError('secret-exception'), 'gateway_error')]:
            with self.subTest(label=label):
                self.bridge.uncertain = False
                log = StringIO()
                with patch.object(bridge, 'gateway_reply', side_effect=exc), redirect_stderr(log):
                    self.assertEqual(self.post(self.request())[0], 502)
                self.assertEqual(log.getvalue(), 'kizuna-anthropic: latched: ' + label + '\n')

    def test_concurrent_request_rejected_and_failure_latches(self):
        FakeGateway.entered = threading.Event(); FakeGateway.release = threading.Event()
        FakeGateway.wrong_model = True
        first = []
        thread = threading.Thread(target=lambda: first.append(self.post(self.request())[0]))
        thread.start()
        try:
            self.assertTrue(FakeGateway.entered.wait(5))
            self.assert_busy(self.request())
        finally:
            FakeGateway.release.set()
            thread.join(5)
        self.assertEqual(first, [502])
        self.assert_busy(self.request())
        self.assertEqual(len(FakeGateway.requests), 1)

    def test_unsupported_request_never_reaches_gateway(self):
        request = self.request(); request['thinking'] = {'type':'enabled'}
        self.assertEqual(self.post(request)[0], 400)
        self.assertEqual(FakeGateway.requests, [])
    def test_rejects_reordering_text_after_tool_use(self):
        request = self.request()
        request['messages'] += [{'role':'assistant','content':[{'type':'tool_use','id':'id1','name':'Read','input':{}},{'type':'text','text':'after'}]}, {'role':'user','content':[{'type':'tool_result','tool_use_id':'id1','content':'ok'}]}]
        self.assertEqual(self.post(request)[0], 400)
        self.assertEqual(FakeGateway.requests, [])
    def test_tool_roundtrip(self):
        request = self.request()
        request['messages'] += [{'role':'assistant','content':[{'type':'tool_use','id':'id1','name':'Read','input':{'file_path':'x'}}]}, {'role':'user','content':[{'type':'tool_result','tool_use_id':'id1','content':'actual output'}]}]
        self.assertEqual(self.post(request)[0], 200)
        self.assertEqual(FakeGateway.requests[0]['messages'][-1], {'role':'tool','tool_call_id':'id1','content':'actual output'})
    def test_opt_in_returns_warning_and_only_forwards_text(self):
        self.bridge.claude_code_no_cache = True
        request = self.request()
        request['metadata'] = {'user_id':'not-forwarded'}
        request['messages'] = [{'role':'user','content':[{'type':'text','text':'read','cache_control':{'type':'ephemeral'}}]}]
        conn = http.client.HTTPConnection('127.0.0.1', self.bridge.server_port, timeout=5)
        conn.request('POST', '/v1/messages?beta=true', json.dumps(request), {'Content-Type':'application/json','anthropic-beta':'claude-code-20250219,interleaved-thinking-2025-05-14,effort-2025-11-24'})
        response = conn.getresponse(); body = response.read()
        self.assertEqual(response.status, 200)
        self.assertIn('synthetic zeros', response.getheader('Warning'))
        self.assertIn(b'"input_tokens": 0', body)
        self.assertNotIn('metadata', FakeGateway.requests[0])
        self.assertEqual(FakeGateway.requests[0]['messages'], [{'role':'user','content':'read'}])
        conn.close()
