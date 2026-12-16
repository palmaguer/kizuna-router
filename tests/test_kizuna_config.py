import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'kizuna_config.py'

class ConfigTests(unittest.TestCase):
    def run_cli(self, *args, input=None):
        return subprocess.run([sys.executable, str(CLI), *map(str, args)], input=input, text=True, capture_output=True)

    def test_set_role_changes_only_role_and_preserves_mode(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            config = {'providers': {
                'light': {'type': 'ollama', 'endpoint': 'http://localhost:11434', 'model': 'small', 'weight': 'light', 'context': 4096},
                'heavy': {'type': 'ollama', 'endpoint': 'http://localhost:11434', 'model': 'large', 'weight': 'heavy', 'context': 8192}},
                'roles': {r: 'light' for r in ('coordinator', 'architect', 'developer', 'qa', 'docs')}}
            path.write_text(json.dumps(config))
            path.chmod(0o640)
            result = self.run_cli('set-role', '--config', path, '--role', 'developer', '--profile', 'heavy')
            self.assertEqual(result.returncode, 0, result.stderr)
            config['roles']['developer'] = 'heavy'
            self.assertEqual(json.loads(path.read_text()), config)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_set_role_dry_run_and_show(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            entry = {'type': 'ollama', 'endpoint': 'http://localhost:11434', 'model': 'small', 'weight': 'light', 'context': 4096}
            data = {'providers': {'p': entry}, 'roles': {r: 'p' for r in ('coordinator', 'architect', 'developer', 'qa', 'docs')}}
            raw = json.dumps(data)
            path.write_text(raw)
            result = self.run_cli('show', '--config', path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['profiles'], {'p': 'small'})
            result = self.run_cli('set-role', '--config', path, '--interactive', '--dry-run', input='qa\np\n')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout[result.stdout.index('{'):])['dry_run'])
            self.assertEqual(path.read_text(), raw)

    def test_invalid_config_and_symlink_never_written(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text('{"secret":"credential-value"}')
            for command in ('show', 'set-role'):
                extra = [] if command == 'show' else ['--role', 'qa', '--profile', 'p']
                result = self.run_cli(command, '--config', path, *extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('credential-value', result.stderr + result.stdout)
                self.assertEqual(path.read_text(), '{"secret":"credential-value"}')
            link = Path(d) / 'link'
            link.symlink_to(path)
            result = self.run_cli('set-role', '--config', link, '--role', 'qa', '--profile', 'p')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(link.is_symlink())
            self.assertEqual(path.read_text(), '{"secret":"credential-value"}')

    def test_set_role_rejects_unknown_and_invalid_coordinator(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            def entry(model, weight):
                return {'type': 'ollama', 'endpoint': 'http://localhost:11434', 'model': model, 'weight': weight, 'context': 4096}
            data = {'providers': {'p': entry('small', 'light'), 'h': entry('big', 'heavy')}, 'roles': {r: 'p' for r in ('coordinator', 'architect', 'developer', 'qa', 'docs')}}
            raw = json.dumps(data)
            path.write_text(raw)
            for role, profile in [('qa', 'missing'), ('coordinator', 'h')]:
                result = self.run_cli('set-role', '--config', path, '--role', role, '--profile', profile)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(path.read_text(), raw)

    def test_changed_snapshot_is_not_overwritten(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('config_under_test', CLI)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text('original')
            raw, info = module._snapshot(path)
            path.write_text('user edit')
            with self.assertRaises(ValueError):
                module._replace_snapshot(path, raw, info, b'replacement')
            self.assertEqual(path.read_text(), 'user edit')
            self.assertEqual(list(Path(d).iterdir()), [path])

    def test_noninteractive_setup_writes_role_and_unverified_model(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:11434', '--model', 'sample', '--weight', 'light', '--role', 'coordinator')
            self.assertEqual(result.returncode, 0, result.stderr)
            config = json.loads(path.read_text())
            self.assertEqual(config['roles']['coordinator'], 'default')
            self.assertFalse(config['providers']['default']['verified'])
            self.assertEqual(config['providers']['default']['weight'], 'light')

    def test_setup_saves_explicit_context(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama',
                                  '--endpoint', 'http://127.0.0.1:11434', '--model', 'small',
                                  '--weight', 'light', '--role', 'coordinator', '--context', '65536')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(path.read_text())['providers']['default']['context'], 65536)

    def test_setup_rejects_remote_without_opt_in(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama', '--endpoint', 'http://example.com:11434', '--model', 'x', '--weight', 'light', '--role', 'coordinator')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(path.exists())

    def test_setup_rejects_invalid_role_and_weight(self):
        with tempfile.TemporaryDirectory() as d:
            result = self.run_cli('setup', '--config', Path(d) / 'config.json', '--provider', 'ollama', '--endpoint', 'http://localhost:11434', '--model', 'x', '--weight', 'giant', '--role', 'invented')
            self.assertNotEqual(result.returncode, 0)

    def test_interactive_setup_accepts_two_distinct_models(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            answers = 'ollama\nhttp://127.0.0.1:11434\nsmall\nlight\n65536\ncoordinator\ny\nopenai\nhttp://127.0.0.1:1234/v1\nlarge\nheavy\n32768\ndeveloper,qa\nn\n'
            result = self.run_cli('setup', '--config', path, '--interactive', input=answers)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = json.loads(path.read_text())
            self.assertNotEqual(config['roles']['coordinator'], config['roles']['developer'])
            self.assertEqual(config['roles']['developer'], config['roles']['qa'])
            self.assertEqual(len(config['providers']), 2)
            self.assertEqual(config['providers']['default']['context'], 65536)
            self.assertEqual(config['providers']['provider2']['context'], 32768)

    def test_dry_run_does_not_create_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama', '--endpoint', 'http://localhost:11434', '--model', 'x', '--weight', 'light', '--role', 'coordinator', '--dry-run')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(path.exists())
            self.assertEqual(json.loads(result.stdout)['roles']['coordinator'], 'default')

    def test_setup_rejects_malformed_port(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:bogus', '--model', 'x', '--weight', 'light', '--role', 'coordinator')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(path.exists())

    def test_compatible_discovery_and_redirect_refusal(self):
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                if self.path.startswith('/redirect'):
                    self.send_response(302)
                    self.send_header('Location', 'http://example.com/forbidden')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"data":[{"id":"model-1"}]}')
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = 'http://127.0.0.1:%d' % server.server_port
            for provider in ('openai', 'anthropic'):
                result = self.run_cli('discover', '--provider', provider, '--endpoint', base + '/v1')
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data['models'], ['model-1'])
                self.assertEqual(data['capabilities'], 'unknown')
                self.assertEqual(data['api_identity'], 'unverified')
            result = self.run_cli('discover', '--provider', 'openai', '--endpoint', base + '/redirect')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(paths, ['/v1/models', '/v1/models', '/redirect/models'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_remote_and_credential_endpoints_rejected(self):
        for endpoint in ('http://example.com/v1', 'http://user:secret@127.0.0.1/v1', 'http://127.0.0.1/v1?key=secret'):
            result = self.run_cli('discover', '--provider', 'openai', '--endpoint', endpoint)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('secret', result.stderr)

    def test_no_existing_file_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text('original')
            result = self.run_cli('setup', '--config', path, '--provider', 'ollama', '--endpoint', 'http://localhost:11434', '--model', 'x', '--weight', 'light', '--role', 'coordinator')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_text(), 'original')

    def test_noninteractive_multiple_entries_assign_distinct_roles(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            first = json.dumps({'type': 'ollama', 'endpoint': 'http://localhost:11434', 'model': 'small', 'weight': 'light', 'roles': ['coordinator']})
            second = json.dumps({'type': 'openai', 'endpoint': 'http://localhost:1234/v1', 'model': 'large', 'weight': 'heavy', 'roles': ['developer', 'qa']})
            result = self.run_cli('setup', '--config', path, '--entry', first, '--entry', second)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(path.read_text())
            self.assertNotEqual(data['roles']['coordinator'], data['roles']['developer'])
            self.assertEqual(data['roles']['developer'], data['roles']['qa'])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_interactive_setup_discovers_and_selects_installed_model(self):
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"models":[{"name":"tiny:latest"}]}')
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / 'config.json'
                answers = 'ollama\nhttp://127.0.0.1:%d\n1\nlight\n65536\ncoordinator\nn\n' % server.server_port
                result = self.run_cli('setup', '--config', path, '--interactive', input=answers)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(path.read_text())
                self.assertEqual(data['providers']['default']['model'], 'tiny:latest')
                self.assertTrue(data['providers']['default']['listed'])
                self.assertFalse(data['providers']['default']['verified'])
                self.assertEqual(paths, ['/api/tags'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_discovery_lists_ollama_models_without_loading(self):
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"models":[{"name":"tiny:latest"}]}')
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = self.run_cli('discover', '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:%d' % server.server_port)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['models'], ['tiny:latest'])
            self.assertEqual(paths, ['/api/tags'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

if __name__ == '__main__':
    unittest.main()
