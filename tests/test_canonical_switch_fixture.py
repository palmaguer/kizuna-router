"""Offline canonical config -> adapter -> managed gateway integration fixture."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import kizuna_gateway
import kizuna_opencode
from test_gateway_transition import Fake

ROOT = Path(__file__).resolve().parent.parent


class CanonicalSwitchFixture(unittest.TestCase):
    def test_canonical_fixture_switches_through_cli_entrypoint(self):
        fixture = ROOT / 'tests' / 'fixtures' / 'canonical-switch.json'
        self.assertTrue(fixture.is_file(), 'missing canonical switch fixture')
        config = json.loads(fixture.read_text())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / 'work'
            work.mkdir()
            upstream = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
            upstream.installed = {'fixture-light:1': 'light-digest', 'fixture-a:1': 'a-digest', 'fixture-b:1': 'b-digest'}
            upstream.loaded = {'fixture-light:1': 4096, 'fixture-a:1': 8192}
            upstream.events, upstream.bad_change, upstream.block_change = [], False, False
            upstream.entered, upstream.release = threading.Event(), threading.Event()
            upstream.release.set()
            threading.Thread(target=upstream.serve_forever, daemon=True).start()
            endpoint = 'http://127.0.0.1:%d' % upstream.server_port
            for provider in config['providers'].values():
                provider['endpoint'] = endpoint
            source = root / 'canonical.json'
            source.write_text(json.dumps(config))
            server_holder = []
            original = kizuna_gateway.Gateway
            ready = threading.Event()

            class CapturedGateway(original):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    server_holder.append(self)
                    ready.set()

            # This endpoint is the locally constructed fake; only it gets scratch locks.
            try:
                with patch.object(kizuna_gateway, 'STATE', root / 'fake-locks'), patch.object(kizuna_gateway, 'Gateway', CapturedGateway):
                    worker = threading.Thread(target=kizuna_gateway.main, args=(['--port', '0', '--config-file', str(source), '--allow-unload'],), daemon=True)
                    worker.start()
                    self.assertTrue(ready.wait(3), 'gateway did not start')
                    gw = server_holder[0]
                    generated = kizuna_opencode.install(work, 'http://127.0.0.1:%d/v1' % gw.server_port, config_file=source)
                    self.assertEqual(generated['agent']['architect']['model'], 'kizuna/fixture-b:1')
                    self.assertEqual(generated['provider']['kizuna']['models']['fixture-b:1']['limit']['context'], 16384)
                    conn = http.client.HTTPConnection('127.0.0.1', gw.server_port, timeout=5)
                    conn.request('POST', '/v1/chat/completions', json.dumps({'model': 'fixture-b:1', 'messages': [{'role': 'user', 'content': 'hello'}]}), {'Content-Type': 'application/json'})
                    response = conn.getresponse()
                    body = response.read()
                    conn.close()
                    self.assertEqual(response.status, 200, body)
                    events = upstream.events
                    stop = events.index(('stop', 'fixture-a:1'))
                    load = events.index(('load', 'fixture-b:1'))
                    chat = events.index(('chat', 'fixture-b:1'))
                    stop_light = events.index(('stop', 'fixture-light:1'))
                    load_light = events.index(('load', 'fixture-light:1'))
                    self.assertLess(stop_light, stop)
                    self.assertLess(stop, load)
                    self.assertLess(load, load_light)
                    self.assertLess(load_light, chat)
                    self.assertIn(('ps', ()), events[stop+1:load])
                    self.assertEqual(upstream.loaded, {'fixture-light:1': 4096, 'fixture-b:1': 16384})
                    self.assertFalse((root / 'fake-locks' / 'heavy.pending').exists())
            finally:
                if server_holder:
                    server_holder[0].shutdown()
                if 'worker' in locals():
                    worker.join(5)
                upstream.shutdown()
                upstream.server_close()
