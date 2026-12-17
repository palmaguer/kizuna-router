"""Opt-in native Codex -> Responses bridge -> guarded gateway -> fake Ollama.

KIZUNA_CODEX_BRIDGE_E2E=1 KIZUNA_CODEX_TEMPLATE=/path/to/official-models.json \
 python3 -m unittest discover -s tests -p test_codex_bridge_e2e.py -v
No real inference; macOS sandbox denies outbound non-loopback connections.
"""
import io
import difflib
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from kizuna.runtime.backend import Failure, Model
from kizuna.runtime.controller import Controller
from kizuna.backends.ollama import Ollama
from kizuna.gateway.server import Gateway
from kizuna.integrations import codex as kizuna_codex
from kizuna.gateway import responses as kizuna_responses
from test_opencode_e2e import FakeHandler


class CaptureHandler(kizuna_responses.Handler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        self.server.requests.append(json.loads(raw))
        self.rfile = io.BytesIO(raw)
        super().do_POST()


class OllamaHandler(FakeHandler):
    def do_GET(self):
        models = [{'model': tag, 'digest': 'l' if tag == 'light:1' else 'h', 'context_length': 32768}
                  for tag in (('light:1', 'heavy:1') if self.path == '/api/tags' else sorted(self.server.resident))]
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
        if self.path == '/api/generate':
            if body.get('keep_alive'):
                self.server.resident.add(model)
            else:
                self.server.resident.discard(model)
            self.send_obj({'model': model, 'done': True})
            return
        messages = body.get('messages', [])
        tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
        names = {t['function']['name'] for t in body.get('tools', [])}
        call = None
        if model == 'light:1' and not tool_results and 'multi_agent_v1__spawn_agent' in names:
            call = {'name': 'multi_agent_v1__spawn_agent', 'arguments': {'agent_type': 'developer', 'message': 'Edit fixture.txt to contain PATCHED_CONTENT and report.'}}
        elif model == 'light:1' and len(tool_results) == 1 and 'multi_agent_v1__wait_agent' in names:
            result = json.loads(tool_results[0])
            agent = result.get('agent_id') or result.get('id')
            if agent:
                call = {'name': 'multi_agent_v1__wait_agent', 'arguments': {'targets': [agent], 'timeout_ms': 10000}}
        elif model == 'heavy:1' and not tool_results and 'apply_patch' in names:
            call = {'name': 'apply_patch', 'arguments': {'input': '*** Begin Patch\n*** Update File: fixture.txt\n@@\n-SAFE_FIXTURE_CONTENT\n+PATCHED_CONTENT\n*** End Patch\n'}}
        worker_text = 'WORKER_DONE' if any('Success' in result and 'fixture.txt' in result for result in tool_results) else 'WORKER_FAILED'
        msg = {'role': 'assistant', 'content': '' if call else (worker_text if model == 'heavy:1' else 'COORDINATOR_DONE')}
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


@unittest.skipUnless(os.environ.get('KIZUNA_CODEX_BRIDGE_E2E') == '1', 'opt-in native Codex integration')
class CodexBridgeE2E(unittest.TestCase):
    def test_native_coordinator_developer_edit_through_guarded_gateway(self):
        binary = '/opt/homebrew/bin/codex'
        template = pathlib.Path(os.environ['KIZUNA_CODEX_TEMPLATE'])
        scratch = pathlib.Path.home() / '.hermes/cache/scratch'
        with tempfile.TemporaryDirectory(prefix='kizuna-codex-bridge-', dir=scratch) as temp:
            root = pathlib.Path(temp).resolve()
            for name in ('home', 'work', 'controller', 'tmp'):
                (root / name).mkdir(mode=0o700)
            work = root / 'work'
            (work / 'fixture.txt').write_text('SAFE_FIXTURE_CONTENT\n')
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), OllamaHandler)
            upstream.records = []
            upstream.resident = {'light:1'}
            upstream.controller = Controller(Ollama('http://127.0.0.1:%d' % upstream.server_port), root / 'controller',
                {'light': Model('light:1', 32768, 'light'), 'heavy': Model('heavy:1', 32768, 'heavy')}, {})
            gateway = Gateway(('127.0.0.1', 0), upstream.controller, allow_unload=True)
            bridge = kizuna_responses.Server(('127.0.0.1', 0), 'http://127.0.0.1:%d/v1' % gateway.server_port)
            bridge.RequestHandlerClass = CaptureHandler
            bridge.requests = []
            servers = (upstream, gateway, bridge)
            for server in servers:
                threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                config = root / 'runtime.json'
                config.write_text(json.dumps({'providers': {
                    'light': {'type':'ollama', 'endpoint':'http://127.0.0.1:%d' % upstream.server_port, 'model':'light:1', 'weight':'light', 'context':32768},
                    'heavy': {'type':'ollama', 'endpoint':'http://127.0.0.1:%d' % upstream.server_port, 'model':'heavy:1', 'weight':'heavy', 'context':32768}},
                    'roles': {'coordinator':'light', 'architect':'heavy', 'developer':'heavy', 'qa':'light', 'docs':'light'}}))
                kizuna_codex.install(root / 'home', 'http://127.0.0.1:%d/v1' % bridge.server_port, config, template)
                # macOS rejects nested seatbelt profiles. The outer profile below
                # enforces the test's network and write boundaries instead.
                developer_config = root / 'home' / 'developer.toml'
                developer_config.write_text(developer_config.read_text().replace('sandbox_mode = "read-only"', 'sandbox_mode = "danger-full-access"'))
                env = {'PATH':'/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME':str(root / 'home'),
                       'CODEX_HOME':str(root / 'home'), 'TMPDIR':str(root / 'tmp'), 'CI':'1', 'NO_PROXY':'*', 'no_proxy':'*'}
                profile = '(version 1) (allow default) (deny network-outbound) (allow network-outbound (remote ip "localhost:*")) (deny file-write*) (allow file-write* (subpath "%s") (literal "/dev/null") (literal "/dev/tty"))' % root
                self.assertEqual(subprocess.check_output(['/usr/bin/sandbox-exec', '-p', profile, binary, '--version'], env=env, cwd=work, text=True).strip(), 'codex-cli 0.177.4')
                probe = 'import socket; s=socket.socket(); s.settimeout(2); print(s.connect_ex(("192.0.2.1", 80)))'
                self.assertEqual(subprocess.check_output(['/usr/bin/sandbox-exec', '-p', profile, '/opt/homebrew/bin/python3', '-c', probe], env=env, cwd=work, text=True).strip(), '1')
                try:
                    proc = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, binary, 'exec', '--sandbox', 'danger-full-access', '--skip-git-repo-check', 'Spawn developer to edit fixture.txt, wait and report.'], cwd=work, env=env, capture_output=True, text=True, timeout=30)
                except subprocess.TimeoutExpired as exc:
                    self.fail('timeout stdout=%s stderr=%s native=%s ollama=%s' % (exc.stdout, exc.stderr, json.dumps(bridge.requests), json.dumps(upstream.records)))
                diagnostic = 'stdout=%s\nstderr=%s\nnative=%s\nollama=%s' % (proc.stdout, proc.stderr, json.dumps(bridge.requests), json.dumps(upstream.records))
                if os.environ.get('KIZUNA_E2E_TRACE') == '1': print(diagnostic)
                self.assertEqual(proc.returncode, 0, diagnostic)
                self.assertEqual({r['model'] for r in bridge.requests}, {'light:1', 'heavy:1'}, diagnostic)
                self.assertTrue(all(r.get('reasoning') == {} for r in bridge.requests), diagnostic)
                self.assertTrue(any(any(t.get('name') == 'apply_patch' and t.get('type') == 'custom' for t in r.get('tools', [])) for r in bridge.requests), diagnostic)
                heavy = [b for path, b, _ in upstream.records if path == '/api/chat' and b['model'] == 'heavy:1']
                self.assertTrue(heavy, diagnostic)
                self.assertEqual((work / 'fixture.txt').read_text(), 'PATCHED_CONTENT\n', diagnostic)
                diff = ''.join(difflib.unified_diff(['SAFE_FIXTURE_CONTENT\n'], (work / 'fixture.txt').read_text().splitlines(keepends=True), fromfile='before', tofile='after'))
                self.assertEqual(diff, '--- before\n+++ after\n@@ -1 +1 @@\n-SAFE_FIXTURE_CONTENT\n+PATCHED_CONTENT\n', diagnostic)
                self.assertTrue(any(m.get('role') == 'tool' and 'Success' in m.get('content', '') for b in heavy for m in b['messages']), diagnostic)
                self.assertTrue(any(m.get('role') == 'tool' and 'WORKER_DONE' in m.get('content', '') for path, b, _ in upstream.records if path == '/api/chat' and b['model'] == 'light:1' for m in b['messages']), diagnostic)
                self.assertIn('COORDINATOR_DONE', proc.stdout, diagnostic)
                self.assertTrue(any(path == '/api/generate' and b['model'] == 'heavy:1' and b.get('keep_alive') for path, b, _ in upstream.records), diagnostic)
                self.assertTrue(upstream.records and all(path in ('/api/chat', '/api/generate') and held for path, _, held in upstream.records), diagnostic)
                self.assertFalse(upstream.controller.marker('light').exists())
                self.assertFalse(upstream.controller.marker('heavy').exists())
            finally:
                for server in reversed(servers):
                    server.shutdown()
                    server.server_close()
