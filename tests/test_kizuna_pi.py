import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit

from kizuna.cli.main import main
from kizuna.gateway import server as gateway
from kizuna.integrations import session

from test_lmstudio import FakeLMStudio, LIGHT, NEW, OLD


class PiLauncherTests(unittest.TestCase):
    def test_opens_coordinator_and_uses_gateway_for_other_models(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_home = root / 'user-config'
            runtime = config_home / 'kizuna' / 'runtime.json'
            runtime.parent.mkdir(parents=True)
            with ThreadingHTTPServer(('127.0.0.1', 0), FakeLMStudio) as backend:
                backend.loaded = {OLD: 8192}
                backend.events = []
                backend.stuck = False
                backend.reply_model = None
                worker = threading.Thread(target=backend.serve_forever, daemon=True)
                worker.start()
                origin = f'http://127.0.0.1:{backend.server_port}'
                runtime.write_text(json.dumps({
                    'providers': {
                        name: {'type': 'lmstudio', 'endpoint': origin, 'model': tag,
                               'weight': weight, 'context': context}
                        for name, tag, weight, context in [
                            ('light', LIGHT, 'light', 4096),
                            ('current', OLD, 'heavy', 8192),
                            ('next', NEW, 'heavy', 16384),
                        ]
                    },
                    'roles': {'coordinator': 'light', 'architect': 'next', 'developer': 'current',
                              'qa': 'light', 'docs': 'light'},
                    'connection': {'name': 'fixture', 'fallback': 'light'},
                }))
                launched = {}

                def run_pi(command, *, env):
                    self.assertEqual(command[0], '/test/bin/pi')
                    self.assertEqual(command[3:], ['--offline', '--no-session',
                                                   '--provider', 'kizuna', '--model', LIGHT])
                    self.assertNotIn('LM_API_TOKEN', env)
                    agent_dir = Path(command[2])
                    provider = json.loads((agent_dir / 'models.json').read_text())['providers']['kizuna']
                    self.assertEqual({model['id']: model['contextWindow'] for model in provider['models']},
                                     {LIGHT: 4096, OLD: 8192, NEW: 16384})
                    self.assertEqual(provider['compat']['maxTokensField'], 'max_completion_tokens')
                    local = urlsplit(provider['baseUrl'])
                    self.assertEqual((local.hostname, local.path), ('127.0.0.1', '/v1'))
                    launched.update(agent_dir=agent_dir, port=local.port)
                    for model in (LIGHT, NEW):
                        conn = http.client.HTTPConnection(local.hostname, local.port, timeout=5)
                        try:
                            conn.request('POST', '/v1/chat/completions', json.dumps({
                                'model': model, 'messages': [{'role': 'user', 'content': 'hi'}],
                            }), {'Content-Type': 'application/json'})
                            response = conn.getresponse()
                            body = json.loads(response.read())
                            self.assertEqual(response.status, 200, body)
                            self.assertEqual(body['model'], model)
                        finally:
                            conn.close()
                    return subprocess.CompletedProcess(command, 7)

                try:
                    with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(config_home),
                                                'LM_API_TOKEN': 'fixture-token'}), \
                            patch.object(gateway, 'STATE', root / 'state'), \
                            patch.object(session.shutil, 'which', return_value='/test/bin/pi'), \
                            patch.object(session.subprocess, 'run', side_effect=run_pi):
                        self.assertEqual(main(['pi']), 7)
                finally:
                    backend.shutdown()
                    worker.join()

                self.assertEqual(backend.loaded, {LIGHT: 4096, NEW: 16384})
                self.assertEqual([event[0] for event in backend.events],
                                 ['/api/v1/models/load', '/v1/chat/completions',
                                  '/api/v1/models/unload', '/api/v1/models/load', '/v1/chat/completions'])
                self.assertEqual(backend.events[3][2], {LIGHT: 4096})
                self.assertFalse(launched['agent_dir'].exists())
                with self.assertRaises(ConnectionRefusedError):
                    socket.create_connection(('127.0.0.1', launched['port']), timeout=1)

    def test_missing_pi_does_not_start_gateway(self):
        with patch.object(session, 'load_runtime_settings'), \
                patch.object(session.shutil, 'which', return_value=None), \
                patch.object(session, 'configured_gateway') as gateway_factory:
            self.assertEqual(main(['pi']), 1)
            gateway_factory.assert_not_called()
