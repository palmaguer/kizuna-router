import http.client
import json
import os
import signal
import tempfile
import threading
import time
import subprocess
import sys
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agentctl import Controller, Failure, Model, Ollama
from kizuna_gateway import Gateway


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def respond(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        s = self.server
        if self.path == '/api/tags':
            self.respond({'models': [{'model': k, 'digest': v} for k, v in s.installed.items()]})
        else:
            s.events.append(('ps', tuple(sorted(s.loaded))))
            self.respond({'models': [{'model': k, 'digest': s.installed[k], 'context_length': v} for k, v in s.loaded.items()]})
    def do_POST(self):
        s = self.server
        p = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        tag = p['model']
        if self.path == '/api/generate':
            action = 'load' if p['keep_alive'] else 'stop'
            s.events.append((action, tag))
            if s.block_change:
                s.entered.set()
                s.release.wait(5)
            if action == 'load':
                if getattr(s, 'evict_light', False) and tag != 'light:1':
                    s.loaded.pop('light:1', None)
                s.loaded[tag] = p['options']['num_ctx']
            elif tag != getattr(s, 'stuck_stop', None): s.loaded.pop(tag, None)
            self.respond({'model': tag, 'done': not s.bad_change})
        else:
            s.events.append(('chat', tag))
            s.entered.set()
            s.release.wait(3)
            self.respond({'model': tag, 'done': True, 'message': {'role': 'assistant', 'content': 'ok'}})


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.up = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
        self.up.installed = {'light:1': 'l', 'a:1': 'a', 'b:1': 'b'}
        self.up.loaded = {'light:1': 4096, 'a:1': 4096}
        self.up.events = []
        self.up.bad_change = False
        self.up.evict_light = False
        self.up.block_change = False
        self.up.entered, self.up.release = threading.Event(), threading.Event()
        self.up.release.set()
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        models = {'light': Model('light:1', 4096, 'light'), 'a': Model('a:1', 4096, 'heavy'), 'b': Model('b:1', 4096, 'heavy')}
        self.controller = Controller(Ollama('http://127.0.0.1:%d' % self.up.server_port), Path(self.temp.name), models, {}, wait=.2)
        self.gw = Gateway(('127.0.0.1', 0), self.controller, allow_unload=True)
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()
    def tearDown(self):
        self.up.release.set()
        self.gw.shutdown(); self.gw.server_close()
        self.up.shutdown(); self.up.server_close()
        self.temp.cleanup()
    def post(self, tag):
        c = http.client.HTTPConnection('127.0.0.1', self.gw.server_port, timeout=5)
        c.request('POST', '/v1/chat/completions', json.dumps({'model': tag, 'messages': [{'role': 'user', 'content': 'hello'}]}), {'Content-Type': 'application/json'})
        r = c.getresponse(); r.read(); c.close()
        return r.status
    def test_transition_stops_waits_loads_and_chats(self):
        self.assertEqual(self.post('b:1'), 200)
        events = self.up.events
        light_stop = events.index(('stop', 'light:1'))
        stop = events.index(('stop', 'a:1'))
        load = events.index(('load', 'b:1'))
        light_load = events.index(('load', 'light:1'))
        chat = events.index(('chat', 'b:1'))
        self.assertLess(light_stop, stop); self.assertLess(stop, load)
        self.assertLess(load, light_load); self.assertLess(light_load, chat)
        self.assertIn(('ps', ('a:1',)), events[light_stop+1:stop])
        self.assertIn(('ps', ()), events[stop+1:load])
        self.assertIn(('ps', ('b:1',)), events[load+1:light_load])
        self.assertIn(('ps', ('b:1', 'light:1')), events[light_load+1:chat])

    def test_resident_light_is_stopped_before_heavy_load_with_eviction_policy(self):
        self.up.evict_light = True
        self.assertEqual(self.post('b:1'), 200)
        events = self.up.events
        actions = [e for e in events if e[0] in ('stop', 'load', 'chat')]
        self.assertEqual(actions, [('stop', 'light:1'), ('stop', 'a:1'),
                                   ('load', 'b:1'), ('load', 'light:1'), ('chat', 'b:1')])
        for first, expected, second in zip(actions, [('a:1',), (), ('b:1',), ('b:1', 'light:1')], actions[1:]):
            self.assertIn(('ps', expected), events[events.index(first)+1:events.index(second)])

    def test_cold_loads_heavy_before_light(self):
        self.up.loaded.clear()
        self.assertEqual(self.post('b:1'), 200)
        events = self.up.events
        heavy = events.index(('load', 'b:1'))
        light = events.index(('load', 'light:1'))
        self.assertLess(heavy, light)
        self.assertIn(('ps', ('b:1',)), events[heavy+1:light])
        self.assertIn(('ps', ('b:1', 'light:1')), events[light+1:events.index(('chat', 'b:1'))])

    def test_same_model_no_changes(self):
        self.assertEqual(self.post('a:1'), 200)
        self.assertFalse(any(e[0] in ('stop', 'load') for e in self.up.events))

    def test_default_never_changes_models(self):
        self.gw.allow_unload = False
        self.assertEqual(self.post('b:1'), 502)
        self.assertFalse(any(e[0] in ('stop', 'load', 'chat') for e in self.up.events))

    def test_cli_rejects_allow_unload_without_canonical_config(self):
        result = subprocess.run([sys.executable, 'kizuna_gateway.py', '--allow-unload'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires --config-file', result.stderr)

    def test_missing_model_never_stops_existing(self):
        del self.up.installed['b:1']
        self.assertEqual(self.post('b:1'), 502)
        self.assertFalse(any(e[0] in ('stop', 'load', 'chat') for e in self.up.events))

    def test_uncertain_stop_preserves_marker_and_blocks_retry(self):
        self.up.bad_change = True
        self.assertEqual(self.post('b:1'), 502)
        self.assertTrue(self.controller.marker('light').exists())
        self.assertEqual(self.post('b:1'), 502)
        self.assertEqual([e for e in self.up.events if e[0] in ('stop', 'load', 'chat')], [('stop', 'light:1')])

    def test_heavy_stop_timeout_marks_uncertain_and_does_not_load(self):
        self.up.stuck_stop = 'a:1'
        self.assertEqual(self.post('b:1'), 502)
        self.assertTrue(self.controller.marker('heavy').exists())
        self.assertFalse(self.controller.marker('light').exists())
        self.assertEqual(self.post('b:1'), 502)
        self.assertEqual([e for e in self.up.events if e[0] in ('stop', 'load', 'chat')],
                         [('stop', 'light:1'), ('stop', 'a:1')])

    def test_lock_contention_is_bounded_and_does_not_mutate(self):
        self.gw.queue_seconds = .1
        start = time.monotonic()
        with self.controller.lease(('heavy',)):
            self.assertEqual(self.post('b:1'), 503)
        self.assertLess(time.monotonic() - start, 1)
        self.assertFalse(any(e[0] in ('stop', 'load', 'chat') for e in self.up.events))

    def test_concurrent_requests_cannot_switch_during_inference(self):
        self.up.release.clear()
        results = []
        a = threading.Thread(target=lambda: results.append(self.post('a:1')))
        b = threading.Thread(target=lambda: results.append(self.post('b:1')))
        a.start(); self.assertTrue(self.up.entered.wait(2)); b.start()
        time.sleep(.1)
        self.assertEqual([e for e in self.up.events if e[0] in ('stop', 'load', 'chat')], [('chat', 'a:1')])
        with self.assertRaises(Failure):
            self.controller.switch('b', True)
        self.up.release.set(); a.join(4); b.join(4)
        self.assertEqual(results, [200, 200])
        self.assertEqual([e for e in self.up.events if e[0] in ('stop', 'load', 'chat')],
                         [('chat', 'a:1'), ('stop', 'light:1'), ('stop', 'a:1'),
                          ('load', 'b:1'), ('load', 'light:1'), ('chat', 'b:1')])

    def test_process_crash_during_transition_leaves_marker(self):
        self.up.block_change = True
        self.up.release.clear()
        script = '''from pathlib import Path
import sys
from agentctl import Controller, Model, Ollama
from kizuna_lease import inference_lease
models = {"light": Model("light:1",4096,"light"), "a": Model("a:1",4096,"heavy"), "b": Model("b:1",4096,"heavy")}
c = Controller(Ollama(sys.argv[1]), Path(sys.argv[2]), models, {})
with inference_lease(c, models["b"], True): pass
'''
        proc = subprocess.Popen([sys.executable, '-c', script, self.controller.api.base, self.temp.name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(self.up.entered.wait(3))
            self.assertTrue(self.controller.marker('light').exists())
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=3)
            self.up.release.set()
            self.assertEqual(self.post('b:1'), 502)
            self.assertTrue(self.controller.marker('light').exists())
            self.assertFalse(any(e[0] == 'load' for e in self.up.events))
        finally:
            if proc.poll() is None:
                proc.kill(); proc.wait()
