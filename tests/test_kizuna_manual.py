import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'kizuna_manual.py'


class Handler(BaseHTTPRequestHandler):
    requests = []
    response = {}
    status = 200

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.__class__.requests.append((self.path, data))
        body = json.dumps(self.__class__.response).encode()
        self.send_response(self.__class__.status)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ManualTests(unittest.TestCase):
    def setUp(self):
        Handler.requests, Handler.response, Handler.status = [], {}, 200
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name) / 'config.json'
        self.settings = {'roles': {'coder': {'provider': 'openai', 'endpoint': 'http://127.0.0.1:%d/v1' % self.server.server_port, 'model': 'local-model', 'max_context_tokens': 4096, 'max_output_tokens': 128}}}
        self.write_config()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def write_config(self):
        self.config.write_text(json.dumps(self.settings))

    def run_cli(self, request=None, accepted=True, extra=()):
        args = [sys.executable, str(SCRIPT), '--config', str(self.config), '--role', 'coder']
        if accepted:
            args.append('--accept-manual-residency')
        result = subprocess.run(args + list(extra), input=json.dumps(request or {'messages': [{'role': 'user', 'content': 'hello'}]}), capture_output=True, text=True, timeout=5)
        return result

    def test_openai_completion(self):
        Handler.response = {'model': 'local-model', 'choices': [{'message': {'role': 'assistant', 'content': 'hi'}, 'finish_reason': 'stop'}]}
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output['message']['content'], 'hi')
        self.assertFalse(output['residency_verified'])
        self.assertEqual(Handler.requests[0][1]['max_tokens'], 128)

    def test_anthropic_tools(self):
        self.settings['roles']['coder']['provider'] = 'anthropic'
        self.write_config()
        Handler.response = {'model': 'local-model', 'stop_reason': 'tool_use', 'content': [{'type': 'tool_use', 'id': 'call1', 'name': 'lookup', 'input': {'x': 1}}]}
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}]
        result = self.run_cli({'messages': [{'role': 'user', 'content': 'hello'}], 'tools': tools})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['message']['tool_calls'][0]['function']['name'], 'lookup')
        self.assertEqual(Handler.requests[0][0], '/v1/messages')
        self.assertEqual(Handler.requests[0][1]['tools'][0]['name'], 'lookup')
        self.assertEqual(Handler.requests[0][1]['max_tokens'], 128)

    def test_openai_tools(self):
        call = {'id': 'x', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}
        Handler.response = {'model': 'local-model', 'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [call]}, 'finish_reason': 'tool_calls'}]}
        tools = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}]
        result = self.run_cli({'messages': [{'role': 'user', 'content': 'hello'}], 'tools': tools})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['message']['tool_calls'], [call])
        self.assertEqual(Handler.requests[0][1]['tools'], tools)

    def test_no_opt_in_does_not_dispatch(self):
        result = self.run_cli(accepted=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(Handler.requests, [])
        self.assertIn('--accept-manual-residency', result.stderr)

    def test_wrong_model_and_http_error_fail_closed(self):
        for provider in ('openai', 'anthropic'):
            self.settings['roles']['coder']['provider'] = provider
            self.write_config()
            Handler.response = {'model': 'other', 'choices': [{'message': {'role': 'assistant', 'content': 'x'}, 'finish_reason': 'stop'}], 'content': [{'type': 'text', 'text': 'x'}], 'stop_reason': 'end_turn'}
            result = self.run_cli()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertIn('mismatch', result.stderr)
            Handler.status = 503
            result = self.run_cli()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('503', result.stderr)
            Handler.status = 200

    def test_invalid_configs_and_request_do_not_dispatch(self):
        original = self.settings['roles']['coder'].copy()
        for key, value in [('endpoint', 'http://example.com/v1'), ('model', ''), ('max_context_tokens', True), ('max_output_tokens', 5000), ('provider', 'other')]:
            self.settings['roles']['coder'] = dict(original, **{key: value})
            self.write_config()
            result = self.run_cli()
            self.assertNotEqual(result.returncode, 0, key)
            self.assertEqual(Handler.requests, [])
        self.settings['roles']['coder'] = original
        self.write_config()
        result = self.run_cli({'model': 'other', 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(Handler.requests, [])

    def test_duplicate_config_keys_and_symlink_fail(self):
        self.config.write_text('{"roles": {}, "roles": {}}')
        self.assertNotEqual(self.run_cli().returncode, 0)
        target = self.config.with_name('target.json')
        self.config.rename(target)
        self.config.symlink_to(target)
        self.assertNotEqual(self.run_cli().returncode, 0)
        self.assertEqual(Handler.requests, [])

    def test_abbreviated_flag_rejected(self):
        result = self.run_cli(accepted=False, extra=('--accept-manual',))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(Handler.requests, [])

    def test_connection_reset_is_clean_error(self):
        self.server.shutdown()
        self.server.server_close()
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertNotIn('Traceback', result.stderr)

    def test_malformed_http_is_clean_error(self):
        import socket
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        self.settings['roles']['coder']['endpoint'] = 'http://127.0.0.1:%d' % listener.getsockname()[1]
        self.write_config()
        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(b'garbage\r\n\r\n')
            listener.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = self.run_cli()
        thread.join(2)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Traceback', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_context_attestation_is_explicit_in_output(self):
        Handler.response = {'model': 'local-model', 'choices': [{'message': {'role': 'assistant', 'content': 'hi'}, 'finish_reason': 'stop'}]}
        result = self.run_cli()
        output = json.loads(result.stdout)
        self.assertIn('operator must enforce', output['warning'])
        self.assertFalse(output['context_limit_verified'])
        self.assertFalse(output['output_limit_verified'])


if __name__ == '__main__':
    unittest.main()
