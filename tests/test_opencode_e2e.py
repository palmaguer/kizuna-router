"""Opt-in macOS OpenCode 2.5.1 integration with a scripted fake Ollama.

Run: KIZUNA_OPENCODE_E2E=1 python3 -m unittest discover -s tests -p test_opencode_e2e.py -v
The executable is real; inference and residency responses are scripted, not real models.
"""
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kizuna.runtime.backend import Failure, Model
from kizuna.runtime.controller import Controller
from kizuna.backends.ollama import Ollama
from kizuna.gateway.server import Gateway


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_obj(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        models = [{'model': 'light:1', 'digest': 'l'}, {'model': 'heavy:1', 'digest': 'h'}]
        if self.path == '/api/ps':
            for item in models:
                item['context_length'] = 32768
        self.send_obj({'models': models})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model = body['model']
        lane = 'light' if model == 'light:1' else 'heavy'
        try:
            with self.server.controller.lease(('light', 'heavy')):
                locked = False
        except Failure as exc:
            locked = 'busy' in str(exc)
        self.server.records.append((self.path, body, self.server.controller.marker(lane).exists() and locked))
        title = not body.get('tools')
        count = sum(1 for _, b, _ in self.server.records if b['model'] == model and b.get('tools'))
        if model == 'light:1' and count == 1 and not title:
            self.server.schema = next((t for t in body['tools'] if t['function']['name'] == 'subagent'), None)
            call = {'name': 'subagent', 'arguments': {'description': 'Inspect fixture', 'prompt': 'Read fixture.txt and report its contents.', 'agent': 'worker'}}
        elif model == 'heavy:1' and count == 1:
            call = {'name': 'read', 'arguments': {'path': str(self.server.work / 'fixture.txt')}}
        else:
            call = None
        msg = {'role': 'assistant', 'content': '' if call else ('WORKER_DONE' if lane == 'heavy' else 'COORDINATOR_DONE')}
        if call:
            msg['tool_calls'] = [{'function': call}]
        event = {'model': model, 'done': True, 'done_reason': 'stop', 'message': msg,
                 'prompt_eval_count': 1, 'eval_count': 1}
        data = (json.dumps(event) + '\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@unittest.skipUnless(os.environ.get('KIZUNA_OPENCODE_E2E') == '1', 'opt-in: requires macOS sandbox and OpenCode v2.5.1')
class OpenCodeE2E(unittest.TestCase):
    def test_native_delegation_and_read_through_gateway(self):
        binary = '/opt/homebrew/bin/opencode'
        scratch = '/Users/palmaguer/.hermes/cache/scratch'
        with tempfile.TemporaryDirectory(prefix='kizuna-opencode-', dir=scratch) as temp:
            root = pathlib.Path(temp).resolve()
            for name in ('home', 'config', 'data', 'cache', 'state', 'work', 'controller'):
                (root / name).mkdir(mode=0o700)
            work = root / 'work'
            (work / 'fixture.txt').write_text('SAFE_FIXTURE_CONTENT\n')
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), FakeHandler)
            upstream.records = []
            upstream.work = work
            controller = Controller(Ollama('http://127.0.0.1:%d' % upstream.server_port), root / 'controller',
                                    {'light': Model('light:1', 32768, 'light'), 'heavy': Model('heavy:1', 32768, 'heavy')}, {})
            upstream.controller = controller
            gateway = Gateway(('127.0.0.1', 0), controller)
            threading.Thread(target=upstream.serve_forever, daemon=True).start()
            threading.Thread(target=gateway.serve_forever, daemon=True).start()
            try:
                config = {'autoupdate': False, 'enabled_providers': ['mock'],
                          'provider': {'mock': {'npm': '@ai-sdk/openai-compatible', 'name': 'Fake via gateway',
                              'options': {'baseURL': 'http://127.0.0.1:%d/v1' % gateway.server_port, 'apiKey': 'dummy'},
                              'models': {m: {'name': m, 'limit': {'context': 32768, 'output': 512}} for m in ('light:1', 'heavy:1')}}},
                          'model': 'mock/light:1', 'agent': {'worker': {'mode': 'subagent', 'model': 'mock/heavy:1', 'description': 'Read fixture'}}}
                (work / 'opencode.json').write_text(json.dumps(config))
                env = {'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(root / 'home'),
                       'XDG_CONFIG_HOME': str(root / 'config'), 'XDG_DATA_HOME': str(root / 'data'),
                       'XDG_CACHE_HOME': str(root / 'cache'), 'XDG_STATE_HOME': str(root / 'state'), 'TMPDIR': str(root),
                       'OPENCODE_DISABLE_MODELS_FETCH': 'true', 'OPENCODE_DISABLE_AUTOUPDATE': 'true',
                       'OPENCODE_DISABLE_CLAUDE_CODE': 'true', 'NO_PROXY': '127.0.0.1,localhost,::1',
                       'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1', 'ALL_PROXY': 'http://127.0.0.1:1'}
                profile = '(version 1) (allow default) (deny network-outbound) (allow network-outbound (remote ip "localhost:*")) (deny file-write*) (allow file-write* (subpath "%s") (literal "/dev/null") (literal "/dev/tty"))' % root
                self.assertEqual(subprocess.check_output(['/usr/bin/sandbox-exec', '-p', profile, binary, '--version'], env=env, cwd=str(work), text=True).strip(), 'opencode v2.5.1')
                probe = 'import socket; s=socket.socket(); s.settimeout(2); print(s.connect_ex(("192.0.2.1", 80)))'
                denied = subprocess.check_output(['/usr/bin/sandbox-exec', '-p', profile, '/opt/homebrew/bin/python3', '-c', probe], env=env, cwd=str(work), text=True).strip()
                self.assertEqual(denied, '1', 'sandbox did not deny outbound connect with EPERM')
                proc = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, binary, 'run', '--standalone', '--model', 'mock/light:1', '--format', 'json', 'Delegate fixture inspection to worker.'], cwd=str(work), env=env, capture_output=True, text=True, timeout=90)
                diagnostic = 'schema=%s\nstdout=%s\nstderr=%s\nrecords=%s' % (json.dumps(getattr(upstream, 'schema', None)), proc.stdout, proc.stderr, json.dumps([{'model': b['model'], 'tools': [t['function']['name'] for t in b.get('tools', [])], 'messages': [{'role': m['role'], 'content': m.get('content', '')[:300]} for m in b['messages'] if m['role'] != 'system'], 'marker': held} for _, b, held in upstream.records]))
                if os.environ.get('KIZUNA_E2E_TRACE') == '1':
                    print(json.dumps({'opencode_stdout': proc.stdout, 'opencode_stderr': proc.stderr,
                                      'ollama_requests': upstream.records}, ensure_ascii=False))
                self.assertEqual(proc.returncode, 0, diagnostic)
                heavy = [b for _, b, _ in upstream.records if b['model'] == 'heavy:1']
                self.assertEqual(len(heavy), 2, diagnostic)
                self.assertTrue(any(b['model'] == 'light:1' and any(t['function']['name'] == 'subagent' for t in b.get('tools', [])) for _, b, _ in upstream.records), diagnostic)
                self.assertTrue(all(path == '/api/chat' and held for path, _, held in upstream.records), diagnostic)
                self.assertTrue(any(m.get('role') == 'tool' and 'SAFE_FIXTURE_CONTENT' in m.get('content', '') for m in heavy[1]['messages']), diagnostic)
                self.assertTrue(any('<background-result kind="subagent"' in m.get('content', '') and 'WORKER_DONE' in m.get('content', '') for _, b, _ in upstream.records if b['model'] == 'light:1' for m in b['messages']), diagnostic)
                self.assertIn('COORDINATOR_DONE', proc.stdout, diagnostic)
                self.assertFalse(controller.marker('light').exists())
                self.assertFalse(controller.marker('heavy').exists())
            finally:
                gateway.shutdown()
                gateway.server_close()
                upstream.shutdown()
                upstream.server_close()
