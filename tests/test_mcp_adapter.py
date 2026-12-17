import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from kizuna.integrations import opencode as kizuna_opencode

class AdapterMCPTest(unittest.TestCase):
    def test_opt_in_mcp_role_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); project = root / 'project'; project.mkdir()
            (project / 'a.md').write_text('old\n')
            manifest = root / 'manifest.json'; manifest.write_text(json.dumps({'ok': {'argv': [sys.executable, '-c', 'pass'], 'timeout': 5}}))
            policy = root / 'policy.json'; policy.write_text(json.dumps({'workspace': str(project), 'manifest': str(manifest), 'checks': ['ok'], 'patches': {'p': {'path':'a.md','preimage_sha256':hashlib.sha256(b'old\n').hexdigest(),'diff':'--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-old\n+new\n'}}}))
            fixture = Path(__file__).parent / 'fixtures' / 'canonical-switch.json'
            cfg = kizuna_opencode.install(project, 'http://127.0.0.1:11435/v1', dry_run=True,
                                         config_file=fixture, mcp_policy=str(policy))
            command = cfg['mcp']['kizuna']['command']
            self.assertEqual(command, [sys.executable, '-I', '-m', 'kizuna.integrations.mcp',
                                       '--policy', str(policy.resolve())])
            init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                    'params': {'protocolVersion': '2024-11-05', 'capabilities': {},
                               'clientInfo': {'name': 'test', 'version': '1'}}}
            result = subprocess.run(command, cwd=project, input=json.dumps(init) + '\n',
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['result']['serverInfo']['name'], 'kizuna')
            self.assertEqual(cfg['agent']['qa']['permission']['kizuna_kizuna_qa_run'], 'allow')
            self.assertEqual(cfg['agent']['docs']['permission']['kizuna_kizuna_docs_apply'], 'allow')
            self.assertNotIn('kizuna_kizuna_docs_apply', cfg['agent']['developer']['permission'])
