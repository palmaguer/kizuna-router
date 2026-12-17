import json
import pathlib
import tempfile
import unittest
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from kizuna_router.integrations import claude as adapter


class InstallTest(unittest.TestCase):
    def test_install_and_protected_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            config = root / 'runtime.json'
            config.write_text(json.dumps({'providers': {'small': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'small:local', 'weight': 'light', 'context': 8192}}, 'roles': dict.fromkeys(('coordinator', 'architect', 'developer', 'qa', 'docs'), 'small')}))
            dest = root / 'install'
            dest.mkdir()
            adapter.install(config, 'http://127.0.0.1:11436', dest, dry_run=True)
            self.assertEqual(list(dest.iterdir()), [])
            adapter.install(config, 'http://127.0.0.1:11436', dest)
            with self.assertRaises(ValueError):
                adapter.install(config, 'http://127.0.0.1:11436', dest)
            data = dest / 'adapter.json'
            original = data.read_bytes()
            data.write_text('changed')
            with self.assertRaises(ValueError):
                adapter.uninstall(dest)
            self.assertEqual(data.read_text(), 'changed')
            data.write_bytes(original)
            receipt = dest / 'receipt.json'
            original_receipt = receipt.read_bytes()
            receipt.write_bytes(original_receipt + b' ')
            with self.assertRaises(ValueError):
                adapter.uninstall(dest)
            receipt.write_bytes(original_receipt)
            adapter.uninstall(dest)
            self.assertEqual(list(dest.iterdir()), [])

    def test_launcher_requires_explicit_no_cache_acknowledgement(self):
        with self.assertRaisesRegex(ValueError, 'no-cache'):
            adapter.run('/does/not/exist', '/does/not/exist', '/does/not/exist', 'test')

    @unittest.skipUnless(sys.platform == 'darwin', 'requires macOS sandbox')
    def test_fake_client_reaches_only_selected_endpoint_with_clean_environment(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.end_headers()
        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                config = root / 'runtime.json'
                config.write_text(json.dumps({'providers': {'small': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'small:local', 'weight': 'light', 'context': 8192}}, 'roles': dict.fromkeys(('coordinator', 'architect', 'developer', 'qa', 'docs'), 'small')}))
                dest = root / 'install'
                dest.mkdir()
                adapter.install(config, 'http://127.0.0.1:%d' % server.server_port, dest)
                client = root / 'fake-claude'
                client.write_text('#!/usr/bin/python3\nimport json,os,sys,urllib.request,socket\ns=socket.socket(); denied=s.connect_ex(("192.0.2.1",80)); s.close()\ndata=json.dumps({"args":sys.argv[1:],"env":dict(os.environ),"denied":denied}).encode()\nurllib.request.urlopen(urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"], data=data),timeout=5).read()\n')
                client.chmod(0o700)
                os.environ['KIZUNA_TEST_SECRET'] = 'must-not-leak'
                self.assertEqual(adapter.run(dest, root, client, 'inspect', True), 0)
                self.assertEqual(len(requests), 1)
                self.assertNotIn('KIZUNA_TEST_SECRET', requests[0]['env'])
                self.assertNotEqual(requests[0]['denied'], 0)
                self.assertIn('--restricted', requests[0]['args'])
                self.assertIn('Agent,Read', requests[0]['args'])
        finally:
            os.environ.pop('KIZUNA_TEST_SECRET', None)
            server.shutdown()
            server.server_close()
