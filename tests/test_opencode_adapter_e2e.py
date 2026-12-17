"""Opt-in installed OpenCode v2.5.1 adapter smoke test; fake inference only."""
import json
import hashlib
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kizuna_router.runtime.controller import Controller
from kizuna_router.runtime.ollama import Ollama
from kizuna_router.gateway.server import Gateway
from kizuna_router.config.runtime import load_runtime_config


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, kind='application/json'):
        data = json.dumps(obj).encode() + (b'\n' if kind != 'application/json' else b'')
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        models = [{'model': m.tag, 'digest': m.tag, 'context_length': m.context} for m in self.server.models.values()
                  if self.path != '/api/ps' or m.lane == 'light' or m.tag == self.server.models[self.server.roles[self.server.role]].tag]
        self.reply({'models': models})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model = self.server.controller.by_tag[body['model']]
        self.server.records.append((body, self.server.controller.marker(model.lane).exists()))
        system = ' '.join(m.get('content', '') for m in body['messages'] if m['role'] == 'system')
        tools = body.get('tools', [])
        call = None
        if tools and 'Coordinate the work' in system and not self.server.delegated:
            self.server.delegated = True
            call = {'name': 'subagent', 'arguments': {'description': 'Inspect fixture', 'prompt': 'Read fixture.', 'agent': self.server.role}}
        elif tools and 'Coordinate the work' not in system and not self.server.read_called:
            self.server.read_called = True
            call = {'name': 'read', 'arguments': {'path': str(self.server.work / 'fixture.txt')}}
        elif tools and self.server.role in ('qa', 'docs') and 'Coordinate the work' not in system and not self.server.denied_edit_attempted:
            self.server.denied_edit_attempted = True
            call = {'name': 'edit', 'arguments': {'path': str(self.server.work / 'fixture.txt'), 'oldString': 'SAFE_FIXTURE_CONTENT', 'newString': 'FORBIDDEN'}}
        elif tools and self.server.role in ('qa', 'docs') and 'Coordinate the work' not in system and not self.server.denied_bash_attempted:
            self.server.denied_bash_attempted = True
            call = {'name': 'bash', 'arguments': {'command': 'touch shell-created.txt', 'description': 'Forbidden test'}}
        elif tools and self.server.role in ('qa', 'docs') and 'Coordinate the work' not in system and not self.server.mcp_called:
            self.server.mcp_called = True
            call = ({'name': 'kizuna_kizuna_qa_run', 'arguments': {'check': 'safe'}} if self.server.role == 'qa'
                    else {'name': 'kizuna_kizuna_docs_apply', 'arguments': {'patch_id': 'p'}})
        elif tools and self.server.role == 'developer' and 'Coordinate the work' not in system and not self.server.edit_called:
            self.server.edit_called = True
            call = {'name': 'edit', 'arguments': {'path': str(self.server.work / 'fixture.txt'), 'oldString': 'SAFE_FIXTURE_CONTENT', 'newString': 'SAFE_EDITED_CONTENT'}}
        msg = {'role': 'assistant', 'content': '' if call else 'INSTALLED_ADAPTER_OK'}
        if call:
            msg['tool_calls'] = [{'function': call}]
        self.reply({'model': model.tag, 'done': True, 'done_reason': 'stop',
                    'message': msg, 'prompt_eval_count': 1, 'eval_count': 1}, 'application/x-ndjson')


@unittest.skipUnless(os.environ.get('KIZUNA_OPENCODE_E2E') == '1', 'opt-in: macOS sandbox and OpenCode v2.5.1')
class InstalledAdapterE2E(unittest.TestCase):
    def test_installed_agent_routes_to_guard(self):
        with tempfile.TemporaryDirectory(prefix='kizuna-adapter-', dir='/Users/palmaguer/.hermes/cache/scratch') as temp:
            root = pathlib.Path(temp).resolve()
            for name in ('home', 'config', 'data', 'cache', 'state', 'work', 'controller'):
                (root / name).mkdir(mode=0o700)
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
            endpoint = 'http://127.0.0.1:%d' % upstream.server_port
            source = root / 'canonical.json'
            source.write_text(json.dumps({'providers': {
                'small': {'type': 'ollama', 'endpoint': endpoint, 'model': 'fixture-small:3b', 'weight': 'light', 'context': 6144},
                'large': {'type': 'ollama', 'endpoint': endpoint, 'model': 'fixture-large:27b', 'weight': 'heavy', 'context': 24576}},
                'roles': {'coordinator': 'small', 'architect': 'large', 'developer': 'large', 'qa': 'small', 'docs': 'small'}}))
            endpoint, models, roles = load_runtime_config(source)
            upstream.models, upstream.records, upstream.roles = models, [], roles
            controller = Controller(Ollama(endpoint), root / 'controller', models, roles)
            upstream.controller = controller
            gateway = Gateway(('127.0.0.1', 0), controller)
            threading.Thread(target=upstream.serve_forever, daemon=True).start()
            threading.Thread(target=gateway.serve_forever, daemon=True).start()
            try:
                work = root / 'work'
                (work / 'fixture.txt').write_text('SAFE_FIXTURE_CONTENT\n')
                (work / 'fixture.md').write_text('old\n')
                manifest = root / 'manifest.json'
                manifest.write_text(json.dumps({'safe': {'argv': ['/usr/bin/python3', '-c', 'print("BRIDGE_QA_OK")'], 'timeout': 5}}))
                policy = root / 'policy.json'
                policy.write_text(json.dumps({'workspace': str(work), 'manifest': str(manifest), 'checks': ['safe'], 'patches': {'p': {'path': 'fixture.md', 'preimage_sha256': hashlib.sha256(b'old\n').hexdigest(), 'diff': '--- a/fixture.md\n+++ b/fixture.md\n@@ -1 +1 @@\n-old\n+new\n'}}}))
                upstream.work, upstream.role = work, 'developer'
                upstream.delegated, upstream.read_called = False, False
                adapter = pathlib.Path(__file__).resolve().parent.parent / 'kizuna_opencode.py'
                result = subprocess.run(['/usr/bin/python3', str(adapter), 'install', '--destination', str(work),
                                         '--gateway', 'http://127.0.0.1:%d/v1' % gateway.server_port,
                                         '--config-file', str(source), '--mcp-policy', str(policy)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                generated = json.loads((work / 'opencode.json').read_text())
                self.assertEqual(set(generated['provider']['kizuna']['models']), {'fixture-small:3b', 'fixture-large:27b'})
                for model in models.values():
                    self.assertEqual(generated['provider']['kizuna']['models'][model.tag]['limit']['context'], model.context)
                env = {'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(root / 'home'),
                       'XDG_CONFIG_HOME': str(root / 'config'), 'XDG_DATA_HOME': str(root / 'data'),
                       'XDG_CACHE_HOME': str(root / 'cache'), 'XDG_STATE_HOME': str(root / 'state'), 'TMPDIR': str(root),
                       'OPENCODE_DISABLE_MODELS_FETCH': 'true', 'OPENCODE_DISABLE_AUTOUPDATE': 'true',
                       'OPENCODE_DISABLE_CLAUDE_CODE': 'true', 'NO_PROXY': '127.0.0.1,localhost,::1',
                       'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1', 'ALL_PROXY': 'http://127.0.0.1:1'}
                profile = '(version 1) (allow default) (deny network-outbound) (allow network-outbound (remote ip "localhost:*")) (deny network-outbound (remote tcp "localhost:11434")) (deny file-write*) (allow file-write* (subpath "%s") (literal "/dev/null") (literal "/dev/tty"))' % root
                probe = 'import socket; s=socket.socket(); s.settimeout(2); print(s.connect_ex(("192.0.2.1", 80)))'
                self.assertEqual(subprocess.check_output(['/usr/bin/sandbox-exec', '-p', profile, '/opt/homebrew/bin/python3', '-c', probe], env=env, cwd=str(work), text=True).strip(), '1')
                command = ['/usr/bin/sandbox-exec', '-p', profile, '/opt/homebrew/bin/opencode']
                self.assertEqual(subprocess.check_output(command + ['--version'], env=env, cwd=str(work), text=True).strip(), 'opencode v2.5.1')
                discovery = subprocess.run(command + ['models', '--standalone'], env=env, cwd=str(work), capture_output=True, text=True, timeout=30)
                self.assertEqual(discovery.returncode, 0, discovery.stdout + discovery.stderr)
                for role in ('coordinator', 'architect', 'developer', 'qa', 'docs'):
                    self.assertIn('kizuna/' + models[roles[role]].tag, discovery.stdout)
                for role in ('architect', 'developer', 'qa', 'docs'):
                    upstream.records.clear()
                    upstream.role = role
                    upstream.delegated, upstream.read_called, upstream.edit_called = False, False, False
                    upstream.denied_edit_attempted = upstream.denied_bash_attempted = False
                    upstream.mcp_called = False
                    proc = subprocess.run(command + ['run', '--standalone', '--agent', 'coordinator', '--format', 'json', 'Respond briefly.'], env=env, cwd=str(work), capture_output=True, text=True, timeout=90)
                    diag = role + ': ' + proc.stdout + '\n' + proc.stderr + '\n' + repr(upstream.records)
                    self.assertEqual(proc.returncode, 0, diag)
                    self.assertIn('INSTALLED_ADAPTER_OK', proc.stdout, diag)
                    self.assertTrue(all(held for body, held in upstream.records), diag)
                    self.assertTrue(any('Coordinate the work' in m.get('content', '') for body, _ in upstream.records for m in body['messages'] if m['role'] == 'system'), diag)
                    coord = next(body for body, _ in upstream.records if body.get('tools') and any(m.get('role') == 'system' and 'Coordinate the work' in m.get('content', '') for m in body['messages']))
                    delegation = next(t['function'] for t in coord['tools'] if t['function']['name'] == 'subagent')
                    self.assertNotIn('- general:', delegation['description'])
                    self.assertNotIn('- explore:', delegation['description'])
                    self.assertTrue(any('SAFE_FIXTURE_CONTENT' in m.get('content', '') for body, _ in upstream.records for m in body['messages'] if m['role'] == 'tool'), diag)
                    child = [body for body, _ in upstream.records if body.get('tools') and any(m.get('role') == 'system' and __import__('kizuna_opencode').PROMPTS[role] in m.get('content', '') for m in body['messages'])]
                    self.assertTrue(child, diag)
                    self.assertTrue(all(body['model'] == models[roles[role]].tag for body in child), diag)
                    self.assertTrue(all(body['options']['num_ctx'] == models[roles[role]].context for body in child), diag)
                    self.assertEqual(coord['model'], models[roles['coordinator']].tag, diag)
                    self.assertEqual(coord['options']['num_ctx'], models[roles['coordinator']].context, diag)
                    names = {tool['function']['name'] for tool in child[0]['tools']}
                    self.assertIn('read', names, diag)
                    self.assertNotIn('bash', names, diag)
                    self.assertEqual('edit' in names, role == 'developer', str(names))
                    self.assertNotIn('subagent', names, diag)
                    if role in ('qa', 'docs'):
                        self.assertTrue(upstream.mcp_called, diag)
                        self.assertIn('kizuna_kizuna_qa_run' if role == 'qa' else 'kizuna_kizuna_docs_apply', names, diag)
                        self.assertNotIn('kizuna_kizuna_docs_apply' if role == 'qa' else 'kizuna_kizuna_qa_run', names, diag)
                        if role == 'qa':
                            self.assertTrue(any('BRIDGE_QA_OK' in m.get('content', '') for body, _ in upstream.records for m in body['messages'] if m['role'] == 'tool'), diag)
                        else:
                            self.assertEqual((work / 'fixture.md').read_text(), 'new\n', diag)
                        self.assertTrue(upstream.denied_edit_attempted and upstream.denied_bash_attempted, role)
                        returned = {m.get('tool_name') for body in child for m in body['messages'] if m.get('role') == 'tool'}
                        self.assertTrue({'edit', 'bash'} <= returned, str(returned))
                        self.assertEqual((work / 'fixture.txt').read_text(), 'SAFE_FIXTURE_CONTENT\n')
                        self.assertFalse((work / 'shell-created.txt').exists())
                    if role == 'developer':
                        self.assertEqual((work / 'fixture.txt').read_text(), 'SAFE_EDITED_CONTENT\n', repr(next(t for t in child[0]['tools'] if t['function']['name'] == 'edit')))
                        (work / 'fixture.txt').write_text('SAFE_FIXTURE_CONTENT\n')
            finally:
                gateway.shutdown()
                gateway.server_close()
                upstream.shutdown()
                upstream.server_close()
