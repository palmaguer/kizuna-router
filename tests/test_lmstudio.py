import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from kizuna.config.runtime import parse_runtime_config
from kizuna.gateway.server import Gateway
from kizuna.backends import runtime_for
from kizuna.runtime.backend import Failure
from kizuna.runtime.controller import Controller

LIGHT, OLD, NEW = 'gemma/light', 'qwen/old', 'qwen/new'
CALL = {'id': 'call_a', 'type': 'function',
        'function': {'name': 'read', 'arguments': '{"path":"README.md"}'}}
TOOLS = [{'type': 'function', 'function': {'name': 'read', 'parameters': {'type': 'object'}}}]


class FakeLMStudio(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.assert_request('/api/v1/models')
        self.respond({'models': [
            {'key': key, 'type': 'llm', 'size_bytes': 500,
             'loaded_instances': ([{'id': f'instance-{key}', 'config': {'context_length': context}}]
                                  if (context := self.server.loaded.get(key)) else [])}
            for key in (LIGHT, OLD, NEW)
        ] + [{'key': 'embedding', 'type': 'embedding', 'loaded_instances': []}]})

    def assert_request(self, path):
        if self.path != path or self.headers.get('Authorization') != 'Bearer fixture-token':
            raise AssertionError('wrong path or missing LM Studio token')

    def do_POST(self):
        self.assert_request(self.path)
        server = self.server
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        server.events.append((self.path, payload, dict(server.loaded)))
        if self.path == '/api/v1/models/load':
            key = payload['model']
            server.loaded[key] = payload['context_length']
            self.respond({'status': 'loaded', 'instance_id': f'instance-{key}'})
        elif self.path == '/api/v1/models/unload':
            instance_id = payload['instance_id']
            if not server.stuck:
                del server.loaded[instance_id.removeprefix('instance-')]
            self.respond({'instance_id': instance_id})
        elif self.path == '/v1/chat/completions':
            if payload.get('tools') and payload['messages'][-1]['role'] != 'tool':
                message = {'role': 'assistant', 'content': None, 'tool_calls': [CALL]}
                finish = 'tool_calls'
            else:
                message = {'role': 'assistant', 'content': 'ok'}
                finish = 'stop'
            self.respond({'model': server.reply_model or payload['model'],
                          'choices': [{'message': message, 'finish_reason': finish}],
                          'usage': {'prompt_tokens': 9, 'completion_tokens': 2}})
        else:
            self.send_error(404)


class LMStudioTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        token = patch.dict(os.environ, {'LM_API_TOKEN': 'fixture-token'})
        token.start()
        self.addCleanup(token.stop)
        self.up = ThreadingHTTPServer(('127.0.0.1', 0), FakeLMStudio)
        self.up.loaded = {LIGHT: 4096, OLD: 8192}
        self.up.events = []
        self.up.stuck = False
        self.up.reply_model = None
        self.serve(self.up)
        self.base = f'http://127.0.0.1:{self.up.server_port}'
        self.config = {'providers': {key: {'type': 'lmstudio', 'endpoint': self.base,
                                         'model': key, 'weight': lane, 'context': context}
                                     for key, lane, context in [(LIGHT, 'light', 4096),
                                                                (OLD, 'heavy', 8192),
                                                                (NEW, 'heavy', 16384)]},
                       'roles': {'coordinator': LIGHT, 'architect': NEW, 'developer': OLD,
                                 'qa': LIGHT, 'docs': LIGHT}}
        data, (endpoint, models, roles) = parse_runtime_config(json.dumps(self.config))
        self.controller = Controller(runtime_for(data, endpoint), Path(self.directory.name) / 'state',
                                     models, roles, wait=0)
        self.gateway = Gateway(('127.0.0.1', 0), self.controller, allow_unload=True)
        self.serve(self.gateway)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def post(self, messages, **options):
        conn = http.client.HTTPConnection('127.0.0.1', self.gateway.server_port, timeout=5)
        try:
            conn.request('POST', '/v1/chat/completions',
                         json.dumps({'model': NEW, 'messages': messages, **options}),
                         {'Content-Type': 'application/json'})
            response = conn.getresponse()
            return response.status, response.read().decode()
        finally:
            conn.close()

    def test_switch_and_replay_tool_call_by_instance_id(self):
        messages = [{'role': 'user', 'content': 'Read README.md'}]
        code, raw = self.post(messages, tools=TOOLS, stream=True,
                              stream_options={'include_usage': True}, max_completion_tokens=200)
        self.assertEqual(code, 200, raw)
        events = [json.loads(line[6:]) for line in raw.splitlines()
                  if line.startswith('data: {')]
        self.assertEqual(events[0]['choices'][0]['delta']['tool_calls'], [dict(CALL, index=0)])
        self.assertEqual(events[-1]['usage']['total_tokens'], 11)
        self.assertIn('data: [DONE]', raw)
        self.assertEqual(self.up.events, [
            ('/api/v1/models/unload', {'instance_id': f'instance-{OLD}'}, {LIGHT: 4096, OLD: 8192}),
            ('/api/v1/models/load', {'model': NEW, 'context_length': 16384}, {LIGHT: 4096}),
            ('/v1/chat/completions', {'model': f'instance-{NEW}', 'messages': messages,
                                    'tools': TOOLS, 'max_tokens': 200, 'stream': False},
             {LIGHT: 4096, NEW: 16384}),
        ])
        messages += [{'role': 'assistant', 'content': '', 'tool_calls': [CALL]},
                     {'role': 'tool', 'content': 'README.md', 'tool_call_id': CALL['id']}]
        code, raw = self.post(messages, tools=TOOLS)
        self.assertEqual(code, 200, raw)
        self.assertEqual(json.loads(raw)['choices'][0]['message']['content'], 'ok')
        self.assertEqual(self.up.events[-1][1]['messages'], messages)
        self.assertEqual(self.up.loaded, {LIGHT: 4096, NEW: 16384})

    def test_unverified_unload_never_loads_the_replacement(self):
        self.up.stuck = True
        code, _ = self.post([{'role': 'user', 'content': 'Hello'}])
        self.assertEqual(code, 502)
        self.assertEqual([event[0] for event in self.up.events], ['/api/v1/models/unload'])
        self.assertEqual(self.up.loaded, {LIGHT: 4096, OLD: 8192})
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_wrong_completion_model_is_not_forwarded(self):
        self.up.reply_model = 'unexpected'
        code, raw = self.post([{'role': 'user', 'content': 'Hello'}], stream=True)
        self.assertEqual(code, 502)
        self.assertNotIn('data:', raw)
        self.assertTrue(self.controller.marker('heavy').exists())

    def test_agent_role_uses_resident_instance_and_reports_inventory_identity(self):
        report = self.controller.run('developer', 'Help with code.', 'Say hello.')
        self.assertEqual((report['response_model'], report['content']), (OLD, 'ok'))
        self.assertEqual(report['inventory_fingerprint'],
                         self.controller.status()['resident'][OLD]['inventory_fingerprint'])
        self.assertEqual(self.up.events[0][1]['model'], f'instance-{OLD}')
        self.assertEqual(self.up.loaded, {LIGHT: 4096, OLD: 8192})

    def test_connect_discover_and_refresh_lmstudio(self):
        path = Path(self.directory.name) / 'runtime.json'

        def run(*args):
            result = subprocess.run([sys.executable, '-m', 'kizuna', *args],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        available = run('models', '--provider', 'lmstudio', '--endpoint', self.base)
        self.assertEqual(set(available['models']), {LIGHT, OLD, NEW})
        result = run('connect', '--provider', 'lmstudio', '--name', 'Mac', '--endpoint', self.base,
                     '--config', str(path), '--fallback', LIGHT, *[
                         option for role, model in self.config['roles'].items()
                         for option in ('--assign', f'{role}={model}')])
        self.assertTrue(all(entry['type'] == 'lmstudio' for entry in result['providers'].values()))
        self.assertEqual(run('refresh', '--config', str(path))['roles']['architect']['model'], NEW)

    def test_interactive_connect_selects_lmstudio_before_asking_for_endpoint(self):
        config_path = Path(self.directory.name) / 'interactive.json'
        checkout = Path(__file__).resolve().parents[1]
        answers = ['invalid', 'LM Studio', 'LM Studio (local)', self.base,
                   LIGHT, NEW, OLD, LIGHT, LIGHT, LIGHT]
        result = subprocess.run(
            [sys.executable, str(checkout / 'kizuna'), 'connect', '--interactive',
             '--config', str(config_path)],
            cwd=self.directory.name, input='\n'.join(answers) + '\n',
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Choose Ollama or LM Studio.', result.stderr)
        self.assertIn('Backend (Ollama/LM Studio)', result.stdout)
        self.assertIn('LM Studio endpoint URL:', result.stdout)
        self.assertNotIn('Ollama endpoint URL:', result.stdout)
        config = json.loads(config_path.read_text())
        self.assertEqual(config['connection']['name'], 'LM Studio (local)')
        self.assertEqual({entry['type'] for entry in config['providers'].values()}, {'lmstudio'})

    def test_mixed_backends_are_rejected(self):
        self.config['providers'][OLD]['type'] = 'ollama'
        with self.assertRaisesRegex(ValueError, 'share one backend'):
            parse_runtime_config(json.dumps(self.config))
