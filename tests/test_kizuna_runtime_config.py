import json
import tempfile
import unittest
from pathlib import Path


def config():
    return {'providers': {
        'default': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'chosen:9b', 'weight': 'light', 'context': 8192, 'remote_opt_in': False, 'listed': False, 'verified': False},
        'provider2': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'other:latest', 'weight': 'heavy', 'context': 16384, 'remote_opt_in': False, 'listed': False, 'verified': False}},
        'roles': {'coordinator': 'default', 'architect': 'provider2', 'developer': 'provider2', 'qa': 'default', 'docs': 'default'}}


class RuntimeConfigTests(unittest.TestCase):
    def test_converts_exact_user_selection(self):
        from kizuna_router.config import runtime as bridge
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(config()))
            endpoint, models, roles = bridge.load_runtime_config(path)
        self.assertEqual(endpoint, 'http://127.0.0.1:11434')
        self.assertEqual((models['default'].tag, models['default'].context, models['default'].lane), ('chosen:9b', 8192, 'light'))
        self.assertEqual((models['provider2'].tag, models['provider2'].context), ('other:latest', 16384))
        self.assertEqual(roles['developer'], 'provider2')

    def test_gateway_opt_in_uses_converted_models_and_roles(self):
        from unittest.mock import patch
        from kizuna_router.gateway import server as kizuna_gateway
        seen = []
        class Server:
            def __init__(self, address, controller, *args):
                seen.append(controller)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def serve_forever(self):
                pass
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(config()))
            with patch.object(kizuna_gateway, 'Gateway', Server):
                self.assertEqual(kizuna_gateway.main(['--config-file', str(path)]), 0)
        controller = seen[0]
        self.assertEqual(controller.api.base, 'http://127.0.0.1:11434')
        self.assertEqual((controller.by_tag['other:latest'].context, controller.by_tag['other:latest'].lane), (16384, 'heavy'))
        self.assertEqual(controller.roles['coordinator'], 'default')

    def test_rejects_invalid_configurations_without_starting_gateway(self):
        from unittest.mock import patch
        from kizuna_router.gateway import server as kizuna_gateway
        cases = []
        def change(section, key, value):
            data = config()
            data['providers'][section][key] = value
            cases.append(data)
        for key, value in [('type', 'openai'), ('type', 'anthropic'), ('context', None),
                           ('context', True), ('context', 0), ('weight', 'heavy'),
                           ('endpoint', 'http://example.com:11434'), ('endpoint', 'https://127.0.0.1:11434'),
                           ('model', 'chosen:cloud')]:
            change('default', key, value)
        change('provider2', 'endpoint', 'http://127.0.0.1:9999')
        change('provider2', 'model', 'chosen:9b')
        change('provider2', 'weight', 'light')
        data = config(); del data['roles']['qa']; cases.append(data)
        data = config(); data['roles']['qa'] = 'missing'; cases.append(data)
        data = config(); data['roles']['coordinator'] = 'provider2'; cases.append(data)
        data = config(); data['providers']['default']['endpoint'] = 'http://example.com:11434'; data['providers']['default']['remote_opt_in'] = True; cases.append(data)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            for data in cases:
                with self.subTest(data=data):
                    path.write_text(json.dumps(data))
                    with patch.object(kizuna_gateway, 'Gateway') as server:
                        self.assertEqual(kizuna_gateway.main(['--config-file', str(path)]), 1)
                        server.assert_not_called()

    def test_configured_gateway_forwards_exact_model_and_context_via_fake_http(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        from kizuna_router.runtime.controller import Controller
        from kizuna_router.runtime.ollama import Ollama
        from kizuna_router.gateway.server import Gateway
        from kizuna_router.config.runtime import load_runtime_config
        from test_kizuna_gateway import FakeOllama
        with tempfile.TemporaryDirectory() as tmp:
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), FakeOllama)
            upstream.paths = []
            upstream.entered = threading.Event()
            upstream.release = threading.Event(); upstream.release.set()
            upstream.reply_model = 'heavy:1'; upstream.done = True
            threading.Thread(target=upstream.serve_forever, daemon=True).start()
            gateway = None
            try:
                data = config()
                for name, tag in [('default', 'light:1'), ('provider2', 'heavy:1')]:
                    data['providers'][name].update(endpoint='http://127.0.0.1:%d' % upstream.server_port, model=tag, context=4096)
                path = Path(tmp) / 'config.json'; path.write_text(json.dumps(data))
                endpoint, models, roles = load_runtime_config(path)
                controller = Controller(Ollama(endpoint), Path(tmp) / 'state', models, roles)
                gateway = Gateway(('127.0.0.1', 0), controller)
                threading.Thread(target=gateway.serve_forever, daemon=True).start()
                connection = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                connection.request('POST', '/v1/chat/completions', json.dumps({'model': 'heavy:1', 'messages': [{'role': 'user', 'content': 'hi'}]}), {'Content-Type': 'application/json'})
                response = connection.getresponse(); body = json.loads(response.read()); connection.close()
                self.assertEqual(response.status, 200)
                self.assertEqual(body['model'], 'heavy:1')
                self.assertEqual(upstream.payload['model'], 'heavy:1')
                self.assertEqual(upstream.payload['options']['num_ctx'], 4096)
                self.assertEqual(upstream.paths, ['/api/chat'])
            finally:
                if gateway:
                    gateway.shutdown(); gateway.server_close()
                upstream.shutdown(); upstream.server_close()

    def test_cloud_named_tag_is_not_treated_as_local(self):
        from kizuna_router.config.runtime import load_runtime_config
        data = config()
        data['providers']['default']['model'] = 'example-cloud:latest'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_runtime_config(path)

    def test_duplicate_json_keys_are_rejected(self):
        from kizuna_router.config.runtime import load_runtime_config
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text('{"providers": {}, "providers": {}, "roles": {}}')
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                load_runtime_config(path)
