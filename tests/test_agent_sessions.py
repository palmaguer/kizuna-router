import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit

from kizuna.cli.main import main
from kizuna.gateway import server as gateway
from kizuna.integrations import session

from test_lmstudio import FakeLMStudio, LIGHT


class AgentSessionsTests(unittest.TestCase):
    def test_agent_commands_route_requests_to_the_configured_coordinator(self):
        clients = ['opencode', 'codex']
        if sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').is_file():
            clients.append('claude')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'runtime.json'
            with ThreadingHTTPServer(('127.0.0.1', 0), FakeLMStudio) as backend:
                backend.loaded, backend.events = {}, []
                backend.stuck, backend.reply_model = False, None
                worker = threading.Thread(target=backend.serve_forever, daemon=True)
                worker.start()
                origin = f'http://127.0.0.1:{backend.server_port}'
                config.write_text(json.dumps({
                    'providers': {'local': {'type': 'lmstudio', 'endpoint': origin, 'model': LIGHT,
                                            'weight': 'light', 'context': 32768}},
                    'roles': dict.fromkeys(('coordinator', 'architect', 'developer', 'qa', 'docs'), 'local'),
                }))
                try:
                    for client in clients:
                        with self.subTest(client=client):
                            homes = []

                            def run(command, *, env, **options):
                                self.assertNotIn('LM_API_TOKEN', env)
                                messages = [{'role': 'user', 'content': 'hi'}]
                                if command[1:4] == ['debug', 'models', '--bundled']:
                                    self.assertEqual(client, 'codex')
                                    return subprocess.CompletedProcess(command, 0, b'{"models":[{"slug":"gpt-5.5"}]}')
                                if client == 'opencode':
                                    self.assertIn('--standalone', command)
                                    file = Path(env['OPENCODE_CONFIG'])
                                    homes.append(file.parent)
                                    data = json.loads(file.read_text())
                                    self.assertEqual(data['default_agent'], 'coordinator')
                                    self.assertEqual(data['model'], f'kizuna/{LIGHT}')
                                    endpoint = data['provider']['kizuna']['options']['baseURL']
                                    suffix, payload = '/chat/completions', {'messages': messages}
                                elif client == 'codex':
                                    self.assertIn('--no-daemon', command)
                                    home = Path(env['CODEX_HOME'])
                                    homes.append(home)
                                    catalog = json.loads((home / 'catalog.json').read_text())
                                    self.assertEqual(catalog['models'][0]['slug'], LIGHT)
                                    line = next(line for line in (home / 'config.toml').read_text().splitlines()
                                                if line.startswith('base_url = '))
                                    endpoint = json.loads(line.partition('=')[2])
                                    suffix, payload = '/responses', {'input': messages, 'stream': True}
                                else:
                                    self.assertIn('--restricted', command)
                                    self.assertEqual(command[command.index('--model') + 1], LIGHT)
                                    self.assertIn('ANTHROPIC_AUTH_TOKEN', env)
                                    self.assertNotIn('ANTHROPIC_API_KEY', env)
                                    homes.append(Path(env['HOME']))
                                    endpoint = env['ANTHROPIC_BASE_URL']
                                    suffix, payload = '/v1/messages', {'messages': messages, 'stream': True,
                                                                      'max_tokens': 32}
                                url = urlsplit(endpoint)
                                with closing(http.client.HTTPConnection(url.hostname, url.port, timeout=5)) as conn:
                                    conn.request('POST', url.path + suffix, json.dumps({'model': LIGHT, **payload}),
                                                 {'Content-Type': 'application/json'})
                                    response = conn.getresponse()
                                    body = response.read()
                                    self.assertEqual(response.status, 200, body)
                                    self.assertIn(b'ok', body)
                                return subprocess.CompletedProcess(command, 0)

                            with patch.dict(os.environ, {'LM_API_TOKEN': 'fixture-token'}), \
                                    patch.object(gateway, 'STATE', root / 'state'), \
                                patch.object(session.shutil, 'which', return_value='/bin/sh'), \
                                    patch.object(session.subprocess, 'run', side_effect=run):
                                self.assertEqual(main([client, '--config-file', str(config)]), 0)
                            self.assertTrue(homes)
                            self.assertTrue(all(not home.exists() for home in homes))
                    self.assertEqual(sum(path == '/v1/chat/completions' for path, *_ in backend.events), len(clients))
                finally:
                    backend.shutdown()
                    worker.join()

    def test_pi_persistent_install_and_uninstall(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            fixture = Path(__file__).parent / 'fixtures' / 'canonical-switch.json'
            argv = ['install', 'pi', '--destination', directory, '--config-file', str(fixture),
                    '--gateway', 'http://127.0.0.1:11435/v1']
            self.assertIsNone(main([*argv, '--dry-run']))
            self.assertEqual(list(path.iterdir()), [])
            self.assertIsNone(main(argv))
            settings = json.loads((path / 'settings.json').read_bytes())
            self.assertEqual(settings, {'defaultProvider': 'kizuna', 'defaultModel': 'fixture-light:1'})
            models = (path / 'models.json').read_bytes()
            (path / 'models.json').write_bytes(models + b' ')
            with self.assertRaises(SystemExit):
                main(['uninstall', 'pi', '--destination', directory])
            self.assertTrue((path / 'settings.json').exists())
            (path / 'models.json').write_bytes(models)
            (path / 'notes.txt').touch()
            self.assertIsNone(main(['uninstall', 'pi', '--destination', directory]))
            self.assertEqual([file.name for file in path.iterdir()], ['notes.txt'])
