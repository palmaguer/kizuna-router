"""Opt-in macOS test: installed Claude Code, real bridge/gateway, fake Ollama only."""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kizuna_router.runtime.controller import Controller
from kizuna_router.runtime.ollama import Ollama
from kizuna_router.config.runtime import load_runtime_config
from kizuna_router.gateway.server import Gateway
from kizuna_router.gateway import anthropic as bridge
from kizuna_router.integrations import claude as kizuna_claude


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value):
        data = json.dumps(value).encode() + b'\n'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({'models': [{'model': m.tag, 'digest': m.tag, 'context_length': m.context}
                               for m in self.server.models.values()]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model = self.server.controller.by_tag[body['model']]
        self.server.records.append((body, self.server.controller.marker(model.lane).exists()))
        names = [x['function']['name'] for x in body.get('tools', [])]
        call = None
        if model.tag == 'fixture-light:9b' and not self.server.delegated and 'Agent' in names:
            self.server.delegated = True
            call = {'name': 'Agent', 'arguments': {'description': 'Inspect fixture', 'prompt': 'Read fixture.txt and report its content.', 'subagent_type': 'developer'}}
        elif model.tag == 'fixture-light:9b' and self.server.error_case and not self.server.missing_read and 'Read' in names:
            self.server.missing_read = True
            call = {'name': 'Read', 'arguments': {'file_path': str(self.server.work / 'nonexistent-background-output')}}
        elif model.tag == 'fixture-heavy:27b' and not self.server.read and 'Read' in names:
            self.server.read = True
            call = {'name': 'Read', 'arguments': {'file_path': str(self.server.work / 'fixture.txt')}}
        message = {'role': 'assistant', 'content': '' if call else 'FAKE_DONE'}
        if call:
            message['tool_calls'] = [{'function': call}]
        self.reply({'model': model.tag, 'done': True, 'done_reason': 'stop', 'message': message, 'prompt_eval_count': 1, 'eval_count': 1})


@unittest.skipUnless(os.environ.get('KIZUNA_CLAUDE_INTEGRATION') == '1', 'set KIZUNA_CLAUDE_INTEGRATION=1 for sandboxed installed Claude Code test')
class ClaudeIntegration(unittest.TestCase):
    def test_native_delegation_and_read_through_guarded_gateway(self):
        self.run_scenario(False)

    def test_missing_background_output_is_reported_as_tool_error(self):
        self.run_scenario(True)

    def run_scenario(self, error_case):
        claude = shutil.which('claude')
        sandbox = '/usr/bin/sandbox-exec'
        self.assertTrue(claude and os.path.isfile(sandbox), 'installed Claude Code and macOS sandbox-exec required')
        scratch = Path.home() / '.hermes/cache/scratch'
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='kizuna-claude-test-', dir=scratch) as tmp:
            root = Path(tmp).resolve()
            for name in ('home', 'work', 'controller'):
                (root / name).mkdir(mode=0o700)
            work = root / 'work'
            (work / 'fixture.txt').write_text('SAFE_FIXTURE_CONTENT\n')
            fake = ThreadingHTTPServer(('127.0.0.1', 0), FakeOllama)
            source = root / 'runtime.json'
            source.write_text(json.dumps({'providers': {'small': {'type': 'ollama', 'endpoint': f'http://127.0.0.1:{fake.server_port}', 'model': 'fixture-light:9b', 'weight': 'light', 'context': 8192}, 'large': {'type': 'ollama', 'endpoint': f'http://127.0.0.1:{fake.server_port}', 'model': 'fixture-heavy:27b', 'weight': 'heavy', 'context': 16384}}, 'roles': {'coordinator': 'small', 'architect': 'large', 'developer': 'large', 'qa': 'small', 'docs': 'small'}}))
            endpoint, models, roles = load_runtime_config(source)
            controller = Controller(Ollama(endpoint), root / 'controller', models, roles)
            fake.models, fake.controller, fake.records, fake.work = models, controller, [], work
            fake.read = fake.delegated = False
            fake.error_case, fake.missing_read = error_case, False
            gateway = Gateway(('127.0.0.1', 0), controller)
            server = bridge.Server(('127.0.0.1', 0), f'http://127.0.0.1:{gateway.server_port}/v1', True)
            servers = (fake, gateway, server)
            for s in servers:
                threading.Thread(target=s.serve_forever, daemon=True).start()
            try:
                origin = f'http://127.0.0.1:{server.server_port}'
                generated = kizuna_claude.generate(source, origin)
                env = {'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(root / 'home'), 'TMPDIR': str(root), 'ANTHROPIC_BASE_URL': origin, 'ANTHROPIC_API_KEY': 'fixture-dummy-not-a-credential', 'MAX_THINKING_TOKENS': '0', 'CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS': '1', 'CLAUDE_CODE_EFFORT_LEVEL': 'auto', 'DISABLE_TELEMETRY': '1', 'DISABLE_ERROR_REPORTING': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'NO_PROXY': '127.0.0.1,localhost,::1', 'HTTP_PROXY': 'http://127.0.0.1:1', 'HTTPS_PROXY': 'http://127.0.0.1:1', 'ALL_PROXY': 'http://127.0.0.1:1'}
                profile = f'(version 1) (allow default) (deny network-outbound) (deny mach-lookup (global-name "com.apple.securityd")) (allow network-outbound (remote ip "localhost:*")) (deny network-outbound (remote tcp "localhost:11434")) (deny file-read* (subpath "{Path.home()}")) (allow file-read* (subpath "{root}")) (deny file-write*) (allow file-write* (subpath "{root}") (literal "/dev/null") (literal "/dev/tty"))'
                probe = 'import socket,json; print(json.dumps([socket.socket().connect_ex((h,p)) for h,p in [("192.0.2.1",80),("127.0.0.1",11434)]]))'
                result = subprocess.run([sandbox, '-p', profile, '/usr/bin/python3', '-c', probe], cwd=work, env=env, capture_output=True, text=True, timeout=10, check=True)
                self.assertEqual(json.loads(result.stdout), [errno.EPERM, errno.EPERM], 'sandbox must actively deny both connections')
                cmd = [sandbox, '-p', profile, claude, '--restricted', '--strict-mcp-config', '--tools', 'Agent,Read', '--permission-mode', 'dontAsk', '--no-session-persistence', '--model', generated['model'], '--agents', json.dumps(generated['agents']), '--output-format', 'stream-json', '--verbose', '-p', 'Delegate to developer to read fixture.txt and report.']
                result = subprocess.run(cmd, env=env, cwd=work, text=True, capture_output=True, timeout=45)
                self.assertEqual(result.returncode, 0, 'Claude exited unsuccessfully (output suppressed)')
                events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
                if error_case:
                    self.assertTrue(fake.missing_read)
                    self.assertTrue(any(block.get('is_error') is True for e in events for block in e.get('message', {}).get('content', []) if isinstance(block, dict)))
                    self.assertTrue(any('[Tool execution failed]\n' in str(m.get('content', '')) for b, _ in fake.records for m in b['messages'] if m.get('role') == 'tool'))
                self.assertTrue(any(e.get('type') == 'result' and not e.get('is_error') and 'FAKE_DONE' in e.get('result', '') for e in events))
                records = fake.records
                self.assertIn('fixture-light:9b', [b['model'] for b, _ in records])
                self.assertIn('fixture-heavy:27b', [b['model'] for b, _ in records])
                self.assertTrue(fake.delegated and fake.read)
                self.assertTrue(records and all(held for _, held in records), 'lane marker must exist for every inference')
                self.assertTrue(any('SAFE_FIXTURE_CONTENT' in str(m.get('content', '')) for b, _ in records if b['model'] == 'fixture-heavy:27b' for m in b['messages'] if m.get('role') == 'tool'))
                self.assertFalse(server.uncertain)
                self.assertEqual((work / 'fixture.txt').read_text(), 'SAFE_FIXTURE_CONTENT\n')
            finally:
                for s in reversed(servers):
                    s.shutdown()
                    s.server_close()
