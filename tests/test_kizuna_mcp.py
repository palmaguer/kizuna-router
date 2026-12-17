import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class MCPTest(unittest.TestCase):
    def test_invalid_initialize_does_not_initialize(self):
        code = 'from kizuna_router.integrations import mcp as kizuna_mcp; kizuna_mcp.serve(None, {}, {})'
        data = '\n'.join(json.dumps(x) for x in [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': None},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]) + '\n'
        p = subprocess.run([sys.executable, '-c', code], cwd=ROOT, input=data, text=True, capture_output=True, timeout=10)
        replies = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertIn('error', replies[0])
        self.assertIn('error', replies[1])

    def test_protocol_errors_and_recovery(self):
        code = 'from kizuna_router.integrations import mcp as kizuna_mcp; kizuna_mcp.serve(None, {}, {})'
        lines = ['{', '{"jsonrpc":"2.0","id":[],"method":"initialize"}',
                 '{"jsonrpc":"2.0","id":1,"id":2,"method":"initialize"}',
                 '{"x":' + '[' * 1100 + '0' + ']' * 1100 + '}',
                 json.dumps({'jsonrpc': '2.0', 'method': 'initialize', 'params': None}),
                 json.dumps({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'}),
                 json.dumps({'jsonrpc': '2.0', 'id': 4, 'method': 'initialize', 'params': {'protocolVersion':'2025-03-26', 'capabilities':{}, 'clientInfo':{'name':'test', 'version':'1'}}})]
        p = subprocess.run([sys.executable, '-c', code], cwd=ROOT, input='\n'.join(lines)+'\n', text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        replies = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([r.get('error', {}).get('code') for r in replies], [-32700, -32600, -32700, -32700, -32600, None])
        self.assertEqual(replies[1]['id'], None)
        self.assertEqual(replies[-1]['id'], 4)

    def test_oversized_line_is_rejected_and_next_request_survives(self):
        code = 'from kizuna_router.integrations import mcp as kizuna_mcp; kizuna_mcp.serve(None, {}, {})'
        payload = b'{"jsonrpc":"2.0","id":1,"method":"initialize","padding":"' + b'x' * (2 * 1024 * 1024) + b'"}\n' + json.dumps({'jsonrpc':'2.0','id':7,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'test','version':'1'}}}).encode() + b'\n'
        p = subprocess.run([sys.executable, '-c', code], cwd=ROOT, input=payload, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        replies = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual(replies[0]['error']['code'], -32700)
        self.assertEqual(replies[1]['id'], 7)

    def test_json_file_size_and_nesting_limits(self):
        from kizuna_router.integrations import mcp as kizuna_mcp
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'policy.json'
            path.write_text('"' + 'x' * (1024 * 1024) + '"')
            with self.assertRaises(ValueError):
                kizuna_mcp.read_json(path)
            path.write_text('[' * 1100 + '0' + ']' * 1100)
            with self.assertRaises(ValueError):
                kizuna_mcp.read_json(path)

    def test_qa_bounded_capture_drains_both_streams(self):
        from kizuna_router.workflows import checks as agentctl
        from unittest.mock import patch
        script = 'import os; os.write(1,b"a"*2000000+b"OUT_END"); os.write(2,b"b"*2000000+b"ERR_END")'
        manifest = {'check': {'argv': [sys.executable, '-c', script], 'timeout': 10}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(agentctl.tempfile, 'TemporaryFile', side_effect=AssertionError('unbounded storage')):
            result = agentctl.run_check(Path(tmp), 'check', manifest, bounded_output=True)
        self.assertEqual(result['exit_code'], 0)
        self.assertTrue(result['stdout_truncated'])
        self.assertTrue(result['stderr_truncated'])
        self.assertTrue(result['stdout'].endswith('OUT_END'))
        self.assertTrue(result['stderr'].endswith('ERR_END'))
        self.assertLessEqual(len(result['stdout'].encode()), 16384)

    def test_qa_bounded_capture_timeout_and_exit(self):
        from kizuna_router.workflows import checks as agentctl
        with tempfile.TemporaryDirectory() as tmp:
            for script, timeout, code in [('import sys; print("failure"); sys.exit(7)', 5, 7),
                                          ('import time; print("waiting", flush=True); time.sleep(10)', 0.2, 124)]:
                result = agentctl.run_check(Path(tmp), 'c', {'c': {'argv': [sys.executable, '-c', script], 'timeout': timeout}}, bounded_output=True)
                self.assertEqual(result['exit_code'], code)
                self.assertEqual(result['timed_out'], code == 124)
                self.assertTrue(result['stdout'])

    def test_initialize_rejects_invalid_client_info_before_state_change(self):
        code = 'from kizuna_router.integrations import mcp as kizuna_mcp; kizuna_mcp.serve(None, {}, {})'
        requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': None}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
        p = subprocess.run([sys.executable, '-c', code], cwd=ROOT, input=''.join(json.dumps(r)+'\n' for r in requests), text=True, capture_output=True, timeout=10)
        replies = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertTrue(all('error' in r for r in replies))

    def test_null_params_are_invalid_for_list(self):
        code = 'from kizuna_router.integrations import mcp as kizuna_mcp; kizuna_mcp.serve(None, {}, {})'
        init = {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'test','version':'1'}}}
        bad = {'jsonrpc':'2.0','id':2,'method':'tools/list','params':None}
        p = subprocess.run([sys.executable, '-c', code], cwd=ROOT, input=json.dumps(init)+'\n'+json.dumps(bad)+'\n', text=True, capture_output=True, timeout=10)
        self.assertIn('error', json.loads(p.stdout.splitlines()[1]))

    def test_approved_qa_stdio_denies_write_and_network(self):
        import socket
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
            base = Path(tmp); workspace = base / 'project'; workspace.mkdir()
            (workspace / 'a.md').write_text('old\n')
            listener.bind(('127.0.0.1', 0)); listener.listen(1)
            script = workspace / 'probe.py'
            script.write_text('''import pathlib, socket
try:
 pathlib.Path('bad').write_text('bad')
except OSError:
 print('WRITE_DENIED')
else:
 print('WRITE_ESCAPED')
s = socket.socket(); s.settimeout(1)
try:
 s.connect(('127.0.0.1', %d))
except OSError:
 print('NETWORK_DENIED')
else:
 print('NETWORK_ESCAPED')
''' % listener.getsockname()[1])
            manifest = base / 'manifest.json'
            argv = [sys.executable, str(script)]
            manifest.write_text(json.dumps({'safe': {'argv': argv, 'timeout': 5}}))
            policy = base / 'policy.json'
            policy.write_text(json.dumps({'workspace': str(workspace), 'manifest': str(manifest), 'checks': ['safe'], 'patches': {'p': {'path': 'a.md', 'preimage_sha256': hashlib.sha256(b'old\n').hexdigest(), 'diff': '--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-old\n+new\n'}}}))
            init = {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'test','version':'1'}}}
            def call(i, check):
                return {'jsonrpc':'2.0','id':i,'method':'tools/call','params':{'name':'kizuna_qa_run','arguments':{'check':check}}}
            p = subprocess.run([sys.executable, str(ROOT / 'kizuna_mcp.py'), '--policy', str(policy)], input=''.join(json.dumps(r)+'\n' for r in [init, call(2, 'safe'), call(3, 'arbitrary; touch bad')]), text=True, capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 0, p.stderr)
            replies = [json.loads(line)['result'] for line in p.stdout.splitlines()]
            report = json.loads(replies[1]['content'][0]['text'])
            self.assertEqual(report['argv'], argv)
            self.assertEqual(report['exit_code'], 0, report)
            self.assertIn('WRITE_DENIED', report['stdout'])
            self.assertIn('NETWORK_DENIED', report['stdout'])
            self.assertFalse((workspace / 'bad').exists())
            self.assertTrue(replies[2]['isError'])

    def test_sandboxed_qa_limits_output_timeout_exit_and_setup_failure(self):
        from unittest.mock import patch
        from kizuna_router.integrations import mcp as kizuna_mcp
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            def run(script, timeout=5):
                checks = {'c': {'argv': [sys.executable, '-c', script], 'timeout': timeout}}
                response = kizuna_mcp.call_tool({'name':'kizuna_qa_run', 'arguments':{'check':'c'}}, workspace, checks, {})
                return response, json.loads(response['content'][0]['text'])
            _, result = run('import os; os.write(1,b"a"*200000+b"END"); os.write(2,b"b"*200000+b"END")')
            self.assertEqual(result['exit_code'], 0)
            self.assertTrue(result['stdout_truncated'] and result['stderr_truncated'])
            self.assertTrue(result['stdout'].endswith('END') and result['stderr'].endswith('END'))
            self.assertLessEqual(len(result['stdout'].encode()), 16384)
            _, result = run('import sys; sys.exit(7)')
            self.assertEqual(result['exit_code'], 7)
            _, result = run('import time; time.sleep(10)', 0.2)
            self.assertEqual(result['exit_code'], 124)
            self.assertTrue(result['timed_out'])
            with patch('kizuna_router.workflows.qa_sandbox._SANDBOX', '/missing/sandbox-exec'):
                response, result = run('print("SHOULD_NOT_RUN")')
            self.assertTrue(response['isError'])
            self.assertEqual(result['exit_code'], 125)
            self.assertNotIn('SHOULD_NOT_RUN', result['stdout'])

    def test_policy_rejects_relative_executable(self):
        from kizuna_router.integrations import mcp as kizuna_mcp
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); workspace = base / 'project'; workspace.mkdir()
            manifest = base / 'manifest.json'
            manifest.write_text(json.dumps({'safe': {'argv': ['python3', '-c', 'pass'], 'timeout': 5}}))
            policy = base / 'policy.json'
            policy.write_text(json.dumps({'workspace': str(workspace), 'manifest': str(manifest), 'checks': ['safe'], 'patches': {}}))
            with self.assertRaisesRegex(ValueError, 'invalid approved check'):
                kizuna_mcp.load_policy(str(policy))

    def test_stdio_approved_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); workspace = base / 'project'; workspace.mkdir()
            (workspace / 'a.md').write_text('old\n')
            manifest = base / 'manifest.json'
            manifest.write_text(json.dumps({'safe': {'argv': [sys.executable, '-c', 'print("QA_OK")'], 'timeout': 5}}))
            policy = base / 'policy.json'
            policy.write_text(json.dumps({'workspace': str(workspace), 'manifest': str(manifest), 'checks': ['safe'], 'patches': {'p1': {'path': 'a.md', 'preimage_sha256': hashlib.sha256(b'old\n').hexdigest(), 'diff': '--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-old\n+new\n'}}}))
            requests = [
                {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'test','version':'1'}}},
                {'jsonrpc':'2.0','method':'notifications/initialized'},
                {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'kizuna_qa_run','arguments':{'check':'safe'}}},
                {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'kizuna_docs_apply','arguments':{'patch_id':'p1'}}},
                {'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'kizuna_qa_run','arguments':{'check':'other'}}},
                {'jsonrpc':'2.0','id':6,'method':'tools/call','params':{'name':'kizuna_qa_run','arguments':{'check':'safe','command':'echo bad'}}},
                {'jsonrpc':'2.0','id':7,'method':'tools/call','params':{'name':'kizuna_docs_apply','arguments':{'patch_id':'p1'}}},
            ]
            p = subprocess.run([sys.executable, str(ROOT / 'kizuna_mcp.py'), '--policy', str(policy)], input=''.join(json.dumps(r)+'\n' for r in requests), text=True, capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 0, p.stderr)
            responses = [json.loads(line) for line in p.stdout.splitlines()]
            self.assertEqual([r['id'] for r in responses], [1,2,3,4,5,6,7])
            self.assertEqual({t['name'] for t in responses[1]['result']['tools']}, {'kizuna_qa_run','kizuna_docs_apply'})
            self.assertIn('QA_OK', str(responses[2]))
            self.assertEqual((workspace / 'a.md').read_text(), 'new\n')
            self.assertTrue(responses[4]['result']['isError'])
            self.assertTrue(responses[5]['result']['isError'])
            self.assertTrue(responses[6]['result']['isError'])
            restart = subprocess.run([sys.executable, str(ROOT / 'kizuna_mcp.py'), '--policy', str(policy)], input='', text=True, capture_output=True, timeout=15)
            self.assertNotEqual(restart.returncode, 0)
            self.assertEqual(restart.stdout, '')
