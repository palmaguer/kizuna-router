import json
import pathlib
import tempfile
import unittest
from unittest import mock
import hashlib
import http.server
import os
import subprocess
import threading
import time
try:
    import tomllib
except ImportError:
    tomllib = None

from kizuna_router.integrations import codex as kizuna_codex


class CodexAdapterTest(unittest.TestCase):
    def test_install_and_safe_uninstall(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            home = root / 'home'
            home.mkdir()
            config = root / 'runtime.json'
            config.write_text(json.dumps({'providers': {'light': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'small:latest', 'weight': 'light', 'context': 8192}, 'heavy': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'big:latest', 'weight': 'heavy', 'context': 16384}}, 'roles': {'coordinator': 'light', 'architect': 'heavy', 'developer': 'heavy', 'qa': 'light', 'docs': 'light'}}))
            template = root / 'template.json'
            template.write_text(json.dumps({'models': [{'slug': 'gpt-5.5', 'context_window': 272000, 'max_context_window': 272000, 'input_modalities': ['text', 'image']}]}))
            with self.assertRaisesRegex(ValueError, 'template hash'):
                kizuna_codex.install(home, 'http://127.0.0.1:11435/v1', config, template)
            patcher = mock.patch.object(kizuna_codex, 'TEMPLATE_SHA256', hashlib.sha256(template.read_bytes()).hexdigest())
            patcher.start()
            self.addCleanup(patcher.stop)
            kizuna_codex.install(home, 'http://127.0.0.1:11435/v1', config, template, dry_run=True)
            self.assertEqual(list(home.iterdir()), [])
            kizuna_codex.install(home, 'http://127.0.0.1:11435/v1', config, template)
            catalog = json.loads((home / 'catalog.json').read_text())
            self.assertEqual({m['slug'] for m in catalog['models']}, {'small:latest', 'big:latest'})
            small = next(m for m in catalog['models'] if m['slug'] == 'small:latest')
            self.assertEqual(small['context_window'], 8192)
            self.assertLess(small['truncation_policy']['limit'], 8192)
            self.assertIsNone(small['default_reasoning_level'])
            self.assertEqual(small['supported_reasoning_levels'], [])
            self.assertEqual(small['apply_patch_tool_type'], 'freeform')
            self.assertNotIn('model_reasoning_effort', (home / 'config.toml').read_text())
            with self.assertRaises(FileExistsError):
                kizuna_codex.install(home, 'http://127.0.0.1:11435/v1', config, template)
            if tomllib:
                main = tomllib.loads((home / 'config.toml').read_text())
                self.assertEqual(main['model_provider'], 'kizuna')
                self.assertEqual(main['agents']['developer']['config_file'], 'developer.toml')
                developer = tomllib.loads((home / 'developer.toml').read_text())
                self.assertEqual(developer['model'], 'big:latest')
                instructions = developer['developer_instructions']
                self.assertIn('*** Begin Patch\n*** Update File: fixture.txt\n@@\n-SAFE_FIXTURE_CONTENT\n+PATCHED_CONTENT\n*** End Patch', instructions)
                self.assertIn('Do not use a unified diff', instructions)
                self.assertIn('request approval', instructions)
                self.assertIn('Preserve unrelated changes', instructions)
                self.assertNotIn('proposed unified diff', instructions)
                for role in ('architect', 'qa', 'docs'):
                    role_config = tomllib.loads((home / (role + '.toml')).read_text())
                    self.assertEqual(role_config['sandbox_mode'], 'read-only')
                    self.assertIn('do not modify files or execute commands', role_config['developer_instructions'])
            saved = (home / 'qa.toml').read_text()
            (home / 'qa.toml').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'modified'):
                kizuna_codex.uninstall(home)
            self.assertTrue((home / 'config.toml').exists())
            (home / 'qa.toml').write_text(saved)
            kizuna_codex.uninstall(home)
            self.assertEqual(list(home.iterdir()), [])

    @unittest.skipUnless(os.environ.get('KIZUNA_CODEX_E2E') == '1', 'opt-in native Codex test')
    def test_native_delegation(self):
        template = pathlib.Path(os.environ['KIZUNA_CODEX_TEMPLATE'])
        self.assertEqual(subprocess.check_output(['/opt/homebrew/bin/codex', '--version'], text=True).strip(), 'codex-cli 0.177.4')
        requests = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, body['model']))
                inputs = body.get('input', [])
                outs = [x for x in inputs if x.get('type') == 'function_call_output']
                searches = [x for x in inputs if x.get('type') == 'tool_search_output']
                if body['model'] == 'heavy-model:local': output = [message('child finished')]
                elif not searches: output = [{'id':'tsc_1', 'type':'tool_search_call', 'call_id':'search1', 'execution':'client', 'arguments':{'query':'spawn_agent wait agent','limit':8}, 'status':'completed'}]
                elif not outs: output = [call('spawn', 'spawn_agent', {'agent_type':'developer', 'message':'Return child finished.'})]
                elif len(outs) == 1:
                    result = outs[0]['output']
                    result = json.loads(result) if isinstance(result, str) else result
                    agent = result.get('agent_id') or result.get('id')
                    output = [call('wait', 'wait_agent', {'targets':[agent], 'timeout_ms':10000})] if agent else [message('spawn failed')]
                else: output = [message('done')]
                response = {'id':'resp_'+str(time.time_ns()), 'object':'response', 'created_at':int(time.time()), 'status':'completed', 'model':body['model'], 'output':output, 'usage':{'input_tokens':1,'output_tokens':1,'total_tokens':2}}
                events = [('response.created', {'type':'response.created', 'response':dict(response, status='in_progress', output=[])})]
                events += [('response.output_item.done', {'type':'response.output_item.done', 'output_index':i, 'item':item}) for i,item in enumerate(output)]
                events += [('response.completed', {'type':'response.completed', 'response':response})]
                data = ''.join('event: '+event+'\ndata: '+json.dumps(value)+'\n\n' for event,value in events).encode()
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.send_header('Content-Length',str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        def message(text): return {'id':'msg_'+text.replace(' ', '_'), 'type':'message', 'role':'assistant', 'status':'completed', 'content':[{'type':'output_text','text':text,'annotations':[]}]}
        def call(id_, name, arguments): return {'id':'fc_'+id_, 'type':'function_call', 'namespace':'multi_agent_v1', 'call_id':'call_'+id_, 'name':name, 'arguments':json.dumps(arguments), 'status':'completed'}
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            home = root / 'home'
            home.mkdir()
            config = root / 'runtime.json'
            config.write_text(json.dumps({'providers': {'light': {'type':'ollama', 'endpoint':'http://127.0.0.1:11434', 'model':'light-model:local', 'weight':'light', 'context':8192}, 'heavy': {'type':'ollama', 'endpoint':'http://127.0.0.1:11434', 'model':'heavy-model:local', 'weight':'heavy', 'context':16384}}, 'roles': {'coordinator':'light', 'architect':'heavy', 'developer':'heavy', 'qa':'light', 'docs':'light'}}))
            kizuna_codex.install(home, 'http://127.0.0.1:%d/v1' % server.server_port, config, template)
            env = {'PATH':os.environ['PATH'], 'HOME':str(home), 'CODEX_HOME':str(home), 'TMPDIR':temp, 'NO_PROXY':'*', 'no_proxy':'*', 'CI':'1'}
            profile = '(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))'
            result = subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, '/opt/homebrew/bin/codex', 'exec', '--sandbox', 'read-only', '--skip-git-repo-check', 'Spawn developer and wait.'], cwd=root, env=env, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(('/v1/responses', 'light-model:local'), requests)
            self.assertIn(('/v1/responses', 'heavy-model:local'), requests, result.stderr)
