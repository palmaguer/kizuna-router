import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from kizuna.cli.main import main as kizuna_main
from kizuna.gateway import anthropic as kizuna_anthropic
from kizuna.gateway import server as kizuna_gateway
from kizuna.gateway import responses as kizuna_responses
from test_gateway_transition import Fake

BIN = Path(sys.executable).parent


class StreamingFake(Fake):
    def respond(self, value):
        body = (json.dumps(value) + '\n').encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ConnectionRoutingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / 'runtime.json'
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), StreamingFake)
        self.upstream.installed = {'light:1': 'l', 'worker:1': 'w', 'backup:1': 'b'}
        self.upstream.loaded = {'light:1': 4096}
        self.upstream.events = []
        self.upstream.bad_change = self.upstream.block_change = False
        self.upstream.entered, self.upstream.release = threading.Event(), threading.Event()
        self.upstream.release.set()
        self.serve(self.upstream)
        self.endpoint = 'http://127.0.0.1:%d' % self.upstream.server_port

    def serve(self, server):
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

    def cli(self, *args, input=None):
        return subprocess.run([sys.executable, '-m', 'kizuna', *args,
                               '--config', str(self.config)], input=input, text=True,
                              capture_output=True, timeout=10)

    def connect(self):
        result = self.cli('connect', '--name', 'workstation', '--endpoint', self.endpoint,
                          '--assign', 'coordinator=light:1', '--assign', 'architect=worker:1',
                          '--assign', 'developer=worker:1', '--assign', 'qa=light:1',
                          '--assign', 'docs=light:1', '--fallback', 'backup:1')
        self.assertEqual(result.returncode, 0, result.stderr)

    def gateway(self, *, default_config=False):
        captured = []
        ready = threading.Event()

        class Capture(kizuna_gateway.Gateway):
            def serve_forever(self):
                captured.append(self)
                ready.set()
                super().serve_forever()

        config_args = [] if default_config else ['--config-file', str(self.config)]
        with patch.object(kizuna_gateway, 'Gateway', Capture), patch.object(
                kizuna_gateway, 'STATE', self.config.parent / 'state'):
            worker = threading.Thread(target=kizuna_main, daemon=True,
                                      args=(['gateway', *config_args, '--port', '0', '--allow-unload'],))
            worker.start()
            self.assertTrue(ready.wait(3), 'gateway did not start')
        server = captured[0]
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        return server

    def post(self, server, path, payload):
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)) as conn:
            conn.request('POST', path, json.dumps(payload), {'Content-Type': 'application/json'})
            response = conn.getresponse()
            return response.status, response.getheader('X-Kizuna-Fallback-Model'), response.read()

    def chat(self, gateway, model, stream=False):
        return self.post(gateway, '/v1/chat/completions', {
            'model': model, 'messages': [{'role': 'user', 'content': 'hello'}], 'stream': stream})

    def test_default_config_is_created_and_used_outside_the_checkout(self):
        config_home = self.config.parent / 'user-config'
        runtime = config_home / 'kizuna' / 'runtime.json'
        env = dict(os.environ, HOME=str(self.config.parent), XDG_CONFIG_HOME=str(config_home))

        def run(*args, input=None):
            return subprocess.run([str(BIN / 'kizuna'), *args], cwd=self.config.parent,
                                  env=env, input=input, text=True, capture_output=True, timeout=10)

        answers = ('\nworkstation\n' + self.endpoint + '\nlight:1\nworker:1\nworker:1\n'
                   'light:1\nlight:1\nbackup:1\n')
        preview = run('connect', '--interactive', '--dry-run', input=answers)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertFalse(config_home.exists())
        result = run('connect', '--interactive', input=answers)
        self.assertEqual(result.returncode, 0, result.stderr)
        original = runtime.read_bytes()
        duplicate = run('connect', '--interactive', input=answers)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertEqual(runtime.read_bytes(), original)
        shown = run('config', 'show')
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout)['roles']['architect'], 'worker:1')
        status = run('status')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)['roles']['architect'], 'worker:1')
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(config_home)}):
            gateway = self.gateway(default_config=True)
        self.assertEqual(self.chat(gateway, 'worker:1')[0], 200)
        switched = run('switch', 'architect')
        self.assertEqual(switched.returncode, 0, switched.stderr)
        self.assertEqual(json.loads(switched.stdout)['model'], 'worker:1')
        role = run('run', 'architect', '--input', '-', input='Plan a change.')
        self.assertEqual(role.returncode, 0, role.stderr)
        self.assertEqual(json.loads(role.stdout)['content'], 'ok')
        (self.config.parent / 'handoff.json').write_text(json.dumps({
            'role': 'coordinator', 'requested_model': 'light:1', 'response_model': 'light:1',
            'finish_reason': 'stop', 'content': json.dumps({
                'phase': 'architecture', 'next_action': 'architecture', 'task': 'Review the design.',
                'acceptance_criteria': ['Explain the design.'], 'reason': 'Approved for review.',
            }),
        }))
        dispatched = run('dispatch', 'handoff.json', '--approve', 'architecture')
        self.assertEqual(dispatched.returncode, 0, dispatched.stderr)
        self.assertEqual(json.loads(dispatched.stdout)['role'], 'architect')
        (self.config.parent / 'checks.json').write_text(json.dumps({
            'smoke': {'argv': [sys.executable, '-c', 'raise SystemExit(7)'], 'timeout': 5},
        }))
        checked = run('qa', 'smoke', '--workspace', '.', '--manifest', 'checks.json')
        self.assertEqual(checked.returncode, 7, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)['exit_code'], 7)
        recovered = run('recover', '--confirm-idle')
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(json.loads(recovered.stdout)['cleared'], [])
        self.assertFalse(self.config.exists())

    def test_interactive_setup_and_refresh_report_missing_roles(self):
        result = self.cli('connect', '--provider', 'ollama', '--interactive', input=(
            'workstation\n' + self.endpoint + '\nlight:1\nworker:1\nworker:1\nlight:1\nlight:1\nbackup:1\n'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('Backend (', result.stdout)
        self.assertIn('Ollama endpoint URL', result.stdout)
        original = self.config.read_bytes()
        del self.upstream.installed['worker:1']
        result = self.cli('refresh')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['connection'], 'workstation')
        self.assertEqual(report['roles']['developer']['effective'], 'backup:1')
        self.assertEqual(report['roles']['architect']['available'], False)
        self.assertIn('unavailable', result.stderr)
        self.assertEqual(self.config.read_bytes(), original)

    def test_gateway_uses_configured_fallback_and_stops_if_both_disappear(self):
        self.connect()
        gateway = self.gateway()
        del self.upstream.installed['worker:1']
        status, fallback, body = self.chat(gateway, 'worker:1', stream=True)
        self.assertEqual((status, fallback), (200, 'backup:1'), body)
        self.assertIn(('chat', 'backup:1'), self.upstream.events)
        del self.upstream.installed['backup:1']
        self.upstream.loaded.pop('backup:1')
        self.upstream.events.clear()
        status, _, body = self.chat(gateway, 'worker:1')
        self.assertEqual(status, 424, body)
        self.assertFalse(any(event[0] == 'chat' for event in self.upstream.events))

    def test_missing_coordinator_can_use_fallback_without_loading_missing_model(self):
        self.connect()
        gateway = self.gateway()
        del self.upstream.installed['light:1']
        self.upstream.loaded.clear()
        status, fallback, body = self.chat(gateway, 'light:1')
        self.assertEqual((status, fallback), (200, 'backup:1'), body)
        self.assertEqual(self.upstream.loaded, {'backup:1': 4096})

    def test_bridges_report_unavailable_models_and_recover_after_inventory_changes(self):
        self.connect()
        gateway = self.gateway()
        endpoint = 'http://127.0.0.1:%d/v1' % gateway.server_port
        messages = [{'role': 'user', 'content': 'hello'}]
        cases = [
            (kizuna_responses.Server, '/v1/responses', {'input': messages}),
            (kizuna_anthropic.Server, '/v1/messages', {'messages': messages, 'max_tokens': 10}),
        ]
        del self.upstream.installed['worker:1']
        for server_type, path, fields in cases:
            with self.subTest(path=path):
                bridge = server_type(('127.0.0.1', 0), endpoint)
                self.serve(bridge)
                request = dict(fields, model='worker:1', stream=True)
                self.upstream.installed.pop('backup:1', None)
                self.upstream.loaded.pop('backup:1', None)
                status, _, body = self.post(bridge, path, request)
                self.assertEqual(status, 424, body)
                self.upstream.installed['backup:1'] = 'b'
                status, fallback, body = self.post(bridge, path, request)
                self.assertEqual((status, fallback), (200, 'backup:1'), body)
