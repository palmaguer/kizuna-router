import http.client
import json
import select
import socket
import time
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kizuna.runtime.backend import Failure, Model
from kizuna.runtime.controller import Controller
from kizuna.backends.ollama import Ollama


class FakeOllama(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *args):
        pass
    def respond(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        models = [{'model': 'light:1', 'digest': 'l'}, {'model': 'heavy:1', 'digest': 'h'}]
        if self.path == '/api/ps':
            if getattr(self.server, 'cold', False):
                models = models[:1]
            for item in models:
                item['context_length'] = 4096
        self.respond({'models': models})
    def do_POST(self):
        self.server.paths.append(self.path)
        self.server.payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.entered.set()
        if self.server.payload.get('stream'):
            events = getattr(self.server, 'events', [
                {'model': self.server.reply_model, 'done': False, 'message': {'role': 'assistant', 'content': 'hello'}},
                {'model': self.server.reply_model, 'done': True, 'done_reason': 'stop', 'message': {'role': 'assistant', 'content': ''}}])
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.send_header('Connection', 'close')
            self.end_headers()
            for i, event in enumerate(events):
                if i == 1:
                    self.server.release.wait(3)
                data = event if isinstance(event, bytes) else (json.dumps(event) + '\n').encode()
                self.wfile.write(data)
                self.wfile.flush()
            self.close_connection = True
            return
        self.server.release.wait(3)
        if getattr(self.server, 'chunked', False):
            data = json.dumps({'model': self.server.reply_model, 'done': True,
                               'message': {'role': 'assistant', 'content': 'hello'}}).encode()
            self.send_response(200)
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.wfile.write(('%x\r\n' % len(data)).encode() + data + b'\r\n0\r\n\r\n')
            return
        if getattr(self.server, 'truncate', False):
            self.send_response(200)
            self.send_header('Content-Length', '100')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(b'{')
            self.close_connection = True
            return
        self.respond(getattr(self.server, 'reply', {'model': self.server.reply_model, 'done': self.server.done,
                      'done_reason': 'stop', 'message': {'role': 'assistant', 'content': 'hello'}}))


class GatewayTests(unittest.TestCase):
    def setUp(self):
        from kizuna.gateway import server as kizuna_gateway
        self.temp = tempfile.TemporaryDirectory()
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), FakeOllama)
        self.upstream.paths = []
        self.upstream.entered = threading.Event()
        self.upstream.release = threading.Event()
        self.upstream.release.set()
        self.upstream.reply_model = 'heavy:1'
        self.upstream.done = True
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        base = 'http://127.0.0.1:%d' % self.upstream.server_port
        models = {'light': Model('light:1', 4096, 'light'), 'heavy': Model('heavy:1', 4096, 'heavy')}
        self.controller = Controller(Ollama(base), Path(self.temp.name), models, {})
        self.gateway = kizuna_gateway.Gateway(('127.0.0.1', 0), self.controller)
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()

    def tearDown(self):
        self.upstream.release.set()
        self.gateway.shutdown()
        self.gateway.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.temp.cleanup()

    def post(self, payload, path='/v1/chat/completions'):
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', path, json.dumps(payload), {'Content-Type': 'application/json'})
        r = c.getresponse()
        result = (r.status, json.loads(r.read()))
        c.close()
        return result

    def request(self, **kw):
        return dict({'model': 'heavy:1', 'messages': [{'role': 'user', 'content': 'hi'}]}, **kw)

    def test_user_text_parts_are_forwarded_as_text(self):
        payload = self.request(messages=[{'role': 'user', 'content': [
            {'type': 'text', 'text': 'Read '},
            {'type': 'text', 'text': 'README.md'},
        ]}])
        status, _ = self.post(payload)
        self.assertEqual(status, 200)
        self.assertEqual(self.upstream.payload['messages'], [
            {'role': 'user', 'content': 'Read README.md'},
        ])

    def test_non_text_user_parts_are_rejected(self):
        for parts in ([], [{'type': 'image_url', 'image_url': {'url': 'http://example.test/image'}}],
                      [{'type': 'text', 'text': None}]):
            with self.subTest(parts=parts):
                status, _ = self.post(self.request(messages=[{'role': 'user', 'content': parts}]))
                self.assertEqual(status, 400)
        self.assertEqual(self.upstream.paths, [])

    def test_parallel_preflight_requests_complete_serially(self):
        entered, release = threading.Event(), threading.Event()
        original = self.controller.api.tags
        calls = []
        def tags():
            calls.append(1)
            if len(calls) == 1:
                entered.set()
                self.assertTrue(release.wait(3))
            return original()
        self.controller.api.tags = tags
        results = []
        def stream_request(label):
            c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
            payload = self.request(stream=True, messages=[{'role': 'user', 'content': label}])
            c.request('POST', '/v1/chat/completions', json.dumps(payload), {'Content-Type': 'application/json'})
            response = c.getresponse()
            results.append((response.status, response.read()))
            c.close()
        first = threading.Thread(target=stream_request, args=('title',))
        second = threading.Thread(target=stream_request, args=('main',))
        first.start()
        self.assertTrue(entered.wait(2))
        self.assertFalse(self.controller.marker('heavy').exists())
        second.start()
        time.sleep(0.15)
        self.assertTrue(second.is_alive(), 'second request failed while preflight held locks')
        self.assertEqual(self.upstream.paths, [])
        release.set()
        first.join(4)
        second.join(4)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(sorted(status for status, _ in results), [200, 200])
        self.assertTrue(all(b'[DONE]' in body for _, body in results))
        self.assertEqual(self.upstream.paths, ['/api/chat', '/api/chat'])
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_lane_release_after_deadline_does_not_admit_request(self):
        from unittest.mock import patch
        self.gateway.queue_seconds = 0.1
        lease = self.controller.lease(('light',))
        lease.__enter__()
        real_sleep = time.sleep
        def late_release(seconds):
            lease.__exit__(None, None, None)
            real_sleep(0.15)
        with patch('kizuna.gateway.server.time.sleep', side_effect=late_release):
            status, body = self.post(self.request())
        self.assertEqual(status, 503)
        self.assertEqual(body['error']['code'], 'gateway_busy')
        self.assertEqual(self.upstream.paths, [])

    def test_busy_deadline_is_distinct_and_does_not_start_upstream(self):
        self.gateway.queue_seconds = 0.15
        start = time.monotonic()
        with self.controller.lease(('light',)):
            status, body = self.post(self.request())
        self.assertEqual(status, 503)
        self.assertEqual(body['error']['code'], 'gateway_busy')
        self.assertGreaterEqual(time.monotonic() - start, 0.12)
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(self.upstream.paths, [])
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_pending_markers_fail_immediately_and_distinctly(self):
        for lane in ('light', 'heavy'):
            with self.subTest(lane=lane):
                self.controller.marker(lane).write_text('{}')
                start = time.monotonic()
                status, body = self.post(self.request())
                self.assertEqual(status, 502)
                self.assertEqual(body['error']['code'], 'inference_uncertain')
                self.assertLess(time.monotonic() - start, 0.5)
                self.assertTrue(self.controller.marker(lane).exists())
                self.assertEqual(self.upstream.paths, [])
                self.controller.marker(lane).unlink()

    def test_preflight_blocking_io_is_not_retried_as_lock_contention(self):
        calls = []
        original = self.controller.api.tags
        def tags():
            calls.append(1)
            if len(calls) == 1:
                try:
                    raise BlockingIOError('upstream unavailable')
                except BlockingIOError as exc:
                    raise Failure('upstream failed') from exc
            return original()
        self.controller.api.tags = tags
        status, body = self.post(self.request())
        self.assertEqual(status, 502)
        self.assertEqual(body['error']['code'], 'inference_uncertain')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.upstream.paths, [])

    def test_full_queue_rejects_stream_without_upstream(self):
        self.gateway.max_waiters = 1
        self.gateway.queue_seconds = 1
        self.upstream.release.clear()
        first_results, second_results = [], []
        first = threading.Thread(target=lambda: first_results.append(self.post(self.request())))
        second = threading.Thread(target=lambda: second_results.append(self.post(self.request())))
        first.start()
        self.assertTrue(self.upstream.entered.wait(2))
        second.start()
        deadline = time.monotonic() + 1
        while not self.gateway._waiters and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.gateway._waiters), 1)
        status, body = self.post(self.request(stream=True))
        self.assertEqual((status, body['error']['code']), (503, 'gateway_busy'))
        self.assertEqual(self.upstream.paths, ['/api/chat'])
        self.upstream.release.set()
        first.join(3)
        second.join(3)
        self.assertEqual(first_results[0][0], 200)
        self.assertEqual(second_results[0][0], 200)

    def test_cli_exposes_bounded_queue_settings(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, '-m', 'kizuna.gateway.server', '--help'],
                                capture_output=True, text=True, check=True)
        self.assertIn('--queue-seconds', result.stdout)
        self.assertIn('--max-waiters', result.stdout)

    def test_queued_request_fails_closed_after_uncertain_upstream(self):
        self.upstream.release.clear()
        self.upstream.done = False
        results = []
        first = threading.Thread(target=lambda: results.append(self.post(self.request())))
        second = threading.Thread(target=lambda: results.append(self.post(self.request())))
        first.start()
        self.assertTrue(self.upstream.entered.wait(2))
        second.start()
        deadline = time.monotonic() + 1
        while not self.gateway._waiters and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.gateway._waiters)
        self.upstream.release.set()
        first.join(3)
        second.join(3)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual([status for status, _ in results], [502, 502])
        self.assertTrue(all(body['error']['code'] == 'inference_uncertain' for _, body in results))
        self.assertTrue(self.controller.marker('heavy').exists())
        self.assertEqual(self.upstream.paths, ['/api/chat'])

    def test_success_holds_lease_until_verified_reply(self):
        self.upstream.release.clear()
        results = []
        t = threading.Thread(target=lambda: results.append(self.post(self.request())))
        t.start()
        self.assertTrue(self.upstream.entered.wait(2))
        self.assertTrue(self.controller.marker('heavy').exists())
        with self.assertRaisesRegex(Failure, 'busy'):
            self.controller.switch('light')
        self.upstream.release.set()
        t.join(5)
        self.assertEqual(results[0][0], 200)
        self.assertEqual(results[0][1]['choices'][0]['message']['content'], 'hello')
        self.assertEqual(self.upstream.paths, ['/api/chat'])
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_stream_unknown_outcome_and_identity_leave_marker(self):
        for events in ([{'model': 'heavy:1', 'done': False, 'message': {'role': 'assistant', 'content': 'partial'}}],
                       [{'model': 'wrong:1', 'done': True, 'message': {'role': 'assistant', 'content': 'bad'}}],
                       [{'model': 'heavy:1', 'done': 'true', 'message': {'role': 'assistant', 'content': 'bad'}}],
                       [b'{not json}\n']):
            with self.subTest(events=events):
                self.upstream.events = events
                c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
                c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                          {'Content-Type': 'application/json'})
                r = c.getresponse()
                self.assertNotIn(b'[DONE]', r.read())
                c.close()
                self.assertTrue(self.controller.marker('heavy').exists())
                self.controller.marker('heavy').unlink()

    def test_disconnected_client_unknown_outcome_keeps_marker(self):
        self.upstream.release.clear()
        self.upstream.events = [
            {'model': 'heavy:1', 'done': False, 'message': {'role': 'assistant', 'content': 'hello'}},
            b'{bad json}\n']
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        self.assertTrue(self.upstream.entered.wait(2))
        c.sock.shutdown(socket.SHUT_RDWR)
        c.close()
        self.upstream.release.set()
        deadline = time.monotonic() + 3
        acquired = False
        while time.monotonic() < deadline:
            try:
                with self.controller.lease(('heavy',)):
                    acquired = True
                    break
            except Failure:
                time.sleep(0.01)
        self.assertTrue(acquired)
        self.assertTrue(self.controller.marker('heavy').exists())
        self.assertEqual(self.post(self.request())[0], 502)
        self.assertEqual(self.upstream.paths, ['/api/chat'])

    def test_disconnected_client_drains_completed_stream(self):
        self.upstream.release.clear()
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        self.assertTrue(self.upstream.entered.wait(2))
        c.sock.shutdown(socket.SHUT_RDWR)
        c.close()
        self.assertTrue(self.controller.marker('heavy').exists())
        self.upstream.release.set()
        deadline = time.monotonic() + 3
        while self.controller.marker('heavy').exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_stream_does_not_release_tools_if_final_event_invalid(self):
        self.upstream.events = [
            {'model': 'heavy:1', 'done': False, 'message': {'role': 'assistant', 'content': '',
             'tool_calls': [{'function': {'name': 'danger', 'arguments': {}}}]}},
            {'model': 'wrong:1', 'done': True, 'message': {'role': 'assistant', 'content': ''}}]
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        r = c.getresponse()
        body = r.read()
        c.close()
        self.assertEqual(r.status, 502)
        self.assertNotIn(b'danger', body)
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_stream_hides_tools_when_post_verification_fails(self):
        self.upstream.events = [
            {'model': 'heavy:1', 'done': True, 'message': {'role': 'assistant', 'content': '',
             'tool_calls': [{'function': {'name': 'danger', 'arguments': {}}}]}}]
        original = self.controller.api.tags
        count = [0]
        def tags():
            count[0] += 1
            result = original()
            if count[0] > 1:
                result['heavy:1'] = 'changed'
            return result
        self.controller.api.tags = tags
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        r = c.getresponse()
        self.assertEqual(r.status, 502)
        self.assertNotIn(b'danger', r.read())
        c.close()
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_opencode_captured_request_shape_and_limits(self):
        # Sanitized equivalent of the v2.5.1 captured tool request.
        tools = [{'type': 'function', 'function': {'name': 'edit',
                  'parameters': {'type': 'object', 'properties': {}}, 'strict': False}}]
        payload = self.request(stream=True, stream_options={'include_usage': True},
                               max_completion_tokens=4096, tools=tools)
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(payload), {'Content-Type': 'application/json'})
        r = c.getresponse()
        body = r.read()
        c.close()
        self.assertEqual(r.status, 200)
        self.assertIn(b'[DONE]', body)
        self.assertEqual(self.upstream.payload['options']['num_predict'], 4096)
        self.assertNotIn('strict', self.upstream.payload['tools'][0]['function'])
        self.assertIn(b'"usage"', body)

    def test_unresolved_tool_history_is_rejected(self):
        call = {'id': 'one', 'type': 'function', 'function': {'name': 'edit', 'arguments': '{}'}}
        for messages in ([{'role': 'assistant', 'content': None, 'tool_calls': [call]}],
                         [{'role': 'assistant', 'content': None, 'tool_calls': [call]},
                          {'role': 'user', 'content': 'continue'}]):
            self.assertEqual(self.post(self.request(messages=messages))[0], 400)
        self.assertEqual(self.upstream.paths, [])

    def test_invalid_opencode_options_are_rejected(self):
        for extra in ({'stream': True, 'stream_options': {'include_usage': 1}},
                      {'stream': True, 'stream_options': {'include_usage': True, 'extra': True}},
                      {'max_completion_tokens': True}, {'max_completion_tokens': 0},
                      {'tool_choice': 'required'},
                      {'tools': [{'type': 'function', 'function': {'name': 'edit',
                                  'parameters': {}, 'strict': True}}]}):
            c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
            c.request('POST', '/v1/chat/completions', json.dumps(self.request(**extra)),
                      {'Content-Type': 'application/json'})
            response = c.getresponse()
            response.read()
            c.close()
            self.assertEqual(response.status, 400)
        self.assertEqual(self.upstream.paths, [])

    def test_nonstream_accepts_chunked_upstream(self):
        self.upstream.chunked = True
        self.assertEqual(self.post(self.request())[0], 200)

    def test_response_ids_are_unique(self):
        first = self.post(self.request())[1]['id']
        second = self.post(self.request())[1]['id']
        self.assertNotEqual(first, second)

    def test_stream_announces_assistant_role(self):
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        r = c.getresponse()
        chunks = [json.loads(line[6:]) for line in r.read().decode().splitlines() if line.startswith('data: {')]
        c.close()
        self.assertEqual(chunks[0]['choices'][0]['delta'].get('role'), 'assistant')

    def test_length_finish_is_not_hidden_by_tool_calls(self):
        self.upstream.reply = {'model': 'heavy:1', 'done': True, 'done_reason': 'length',
                               'message': {'role': 'assistant', 'content': '', 'tool_calls': [
                                   {'function': {'name': 'weather', 'arguments': {}}}]}}
        status, response = self.post(self.request())
        self.assertEqual(status, 200)
        self.assertEqual(response['choices'][0]['finish_reason'], 'length')

    def test_nonstream_tool_call_translation(self):
        self.upstream.reply = {'model': 'heavy:1', 'done': True, 'done_reason': 'stop',
                               'message': {'role': 'assistant', 'content': '', 'tool_calls': [
                                   {'function': {'name': 'weather', 'arguments': {'city': 'Paris'}}}]}}
        tools = [{'type': 'function', 'function': {'name': 'weather', 'parameters': {'type': 'object'}}}]
        status, response = self.post(self.request(tools=tools))
        self.assertEqual(status, 200)
        choice = response['choices'][0]
        self.assertEqual(choice['finish_reason'], 'tool_calls')
        self.assertEqual(json.loads(choice['message']['tool_calls'][0]['function']['arguments']), {'city': 'Paris'})
        self.assertEqual(self.upstream.payload['tools'], tools)

    def test_stream_tool_calls_and_results_translate(self):
        self.upstream.events = [
            {'model': 'heavy:1', 'done': False, 'message': {'role': 'assistant', 'content': '',
                'tool_calls': [{'function': {'name': 'weather', 'arguments': {'city': 'Paris'}}}]}},
            {'model': 'heavy:1', 'done': True, 'done_reason': 'stop', 'message': {'role': 'assistant', 'content': ''}}]
        messages = [{'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_old', 'type': 'function',
                     'function': {'name': 'weather', 'arguments': '{"city":"Rome"}'}}]},
                    {'role': 'tool', 'tool_call_id': 'call_old', 'content': 'sunny'}]
        tools = [{'type': 'function', 'function': {'name': 'weather', 'parameters': {'type': 'object'}}}]
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True, messages=messages, tools=tools)),
                  {'Content-Type': 'application/json'})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        events = [json.loads(line[6:]) for line in r.read().decode().splitlines()
                  if line.startswith('data: {')]
        c.close()
        call = events[0]['choices'][0]['delta']['tool_calls'][0]
        self.assertEqual(call['type'], 'function')
        self.assertTrue(call['id'])
        self.assertEqual(json.loads(call['function']['arguments']), {'city': 'Paris'})
        self.assertEqual(events[-1]['choices'][0]['finish_reason'], 'tool_calls')
        self.assertEqual(self.upstream.payload['tools'], tools)
        self.assertEqual(self.upstream.payload['messages'][0]['tool_calls'][0]['function']['arguments'], {'city': 'Rome'})
        self.assertEqual(self.upstream.payload['messages'][1], {'role': 'tool', 'tool_name': 'weather', 'content': 'sunny'})

    def test_stream_holds_lease_through_terminal_event(self):
        self.upstream.release.clear()
        self.upstream.events = [
            {'model': 'heavy:1', 'done': False, 'message': {'role': 'assistant', 'content': 'hello',
             'tool_calls': [{'function': {'name': 'danger', 'arguments': {}}}]}},
            {'model': 'heavy:1', 'done': True, 'message': {'role': 'assistant', 'content': ''}}]
        c = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps(self.request(stream=True)),
                  {'Content-Type': 'application/json'})
        self.assertTrue(self.upstream.entered.wait(2))
        self.assertTrue(self.controller.marker('heavy').exists())
        self.assertFalse(select.select([c.sock], [], [], 0.2)[0], 'response escaped before final event')
        with self.assertRaisesRegex(Failure, 'busy'):
            self.controller.switch('light')
        self.upstream.release.set()
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader('Content-Type'), 'text/event-stream')
        rest = r.read()
        c.close()
        self.assertIn(b'hello', rest)
        self.assertIn(b'[DONE]', rest)
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_unknown_stream_and_arbitrary_path_are_rejected(self):
        for payload, path in [(self.request(model='unknown:1'), '/v1/chat/completions'),
                              (self.request(), '/api/generate')]:
            self.assertGreaterEqual(self.post(payload, path)[0], 400)
        self.assertEqual(self.upstream.paths, [])

    def test_incomplete_response_leaves_marker(self):
        self.upstream.done = False
        self.assertEqual(self.post(self.request())[0], 502)
        self.assertTrue(self.controller.marker('heavy').exists())
        self.assertGreaterEqual(self.post(self.request())[0], 400)

    def test_wrong_identity_leaves_marker(self):
        self.upstream.reply_model = 'other:1'
        self.assertEqual(self.post(self.request())[0], 502)
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_nonresident_model_is_never_requested(self):
        self.upstream.cold = True
        self.assertEqual(self.post(self.request())[0], 502)
        self.assertEqual(self.upstream.paths, [])
        self.assertFalse(self.controller.marker('heavy').exists())

    def test_truncated_upstream_leaves_marker(self):
        self.upstream.truncate = True
        self.assertEqual(self.post(self.request())[0], 502)
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_remote_upstream_is_rejected(self):
        from kizuna.gateway import server as kizuna_gateway
        self.controller.api.base = 'http://192.0.2.1:11434'
        with self.assertRaises(ValueError):
            kizuna_gateway.Gateway(('127.0.0.1', 0), self.controller)

    def test_local_only_and_strict_payload(self):
        from kizuna.gateway import server as kizuna_gateway
        with self.assertRaises(ValueError):
            kizuna_gateway.Gateway(('0.0.0.0', 0), self.controller)
        for payload in (self.request(keep_alive=0), self.request(model='heavy'),
                        self.request(messages='bad'), self.request(stream='false')):
            self.assertGreaterEqual(self.post(payload)[0], 400)
        self.assertEqual(self.upstream.paths, [])
