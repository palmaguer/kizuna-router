import os
import sys
import tempfile
import unittest
from pathlib import Path


class SandboxTests(unittest.TestCase):
    def test_real_child_can_write_scratch_but_not_workspace(self):
        from kizuna_router.workflows.qa_sandbox import run_approved
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / 'workspace'
            workspace.mkdir()
            script = workspace / 'probe.py'
            script.write_text("import os\nfrom pathlib import Path\nPath(os.environ['TMPDIR'], 'ok').write_text('ok')\ntry:\n Path('bad').write_text('bad')\nexcept PermissionError:\n print('denied')\nelse:\n raise SystemExit(7)\n")
            result = run_approved({'probe': [sys.executable, str(script)]}, 'probe', workspace, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('denied', result.stdout)
            self.assertFalse((workspace / 'bad').exists())

    def test_shell_descendants_symlink_traversal_and_network_denied(self):
        import socket
        from kizuna_router.workflows.qa_sandbox import run_approved
        with tempfile.TemporaryDirectory() as root, socket.socket() as listener:
            ws = Path(root) / 'ws'
            ws.mkdir()
            (ws / 'target').write_text('safe')
            (ws / 'link').symlink_to(ws / 'target')
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            script = ws / 'probe.py'
            script.write_text('''import os, pathlib, socket, subprocess
scratch = pathlib.Path(os.environ['TMPDIR'])
(scratch / 'link').symlink_to(pathlib.Path.cwd())
try:
    os.link('target', scratch / 'hardlink')
    (scratch / 'hardlink').write_text('BAD')
except OSError:
    pass
else:
    raise SystemExit('hardlink escaped')
for target in [pathlib.Path('link'), scratch / 'link' / 'target', scratch / '..' / 'outside']:
    try:
        target.write_text('BAD')
    except OSError:
        pass
    else:
        raise SystemExit('write escaped: ' + str(target))
r = subprocess.run(['/bin/sh', '-c', 'echo BAD > target'], capture_output=True)
assert r.returncode != 0
s = socket.socket()
s.settimeout(1)
try:
    s.connect(('127.0.0.1', PORT))
except OSError:
    pass
else:
    raise SystemExit('network escaped')
print('contained')
'''.replace('PORT', str(port)))
            result = run_approved({'probe': [sys.executable, str(script)]}, 'probe', ws, 5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('contained', result.stdout)
            self.assertEqual((ws / 'target').read_text(), 'safe')

    def test_fail_closed_and_timeout(self):
        from unittest.mock import patch
        from kizuna_router.workflows.qa_sandbox import run_approved
        with tempfile.TemporaryDirectory() as root:
            manifest = {'slow': [sys.executable, '-c', 'import time; time.sleep(10)']}
            self.assertEqual(run_approved(manifest, 'unknown', root).returncode, 125)
            self.assertEqual(run_approved({'x': 'echo x'}, 'x', root).returncode, 125)
            with patch('kizuna_router.workflows.qa_sandbox._SANDBOX', '/missing/sandbox-exec'):
                self.assertEqual(run_approved(manifest, 'slow', root).returncode, 125)
            result = run_approved(manifest, 'slow', root, 0.2)
            self.assertEqual(result.returncode, 124)
            self.assertIn('timed out', result.stderr)

    def test_no_inherited_secret_or_descriptor(self):
        from kizuna_router.workflows.qa_sandbox import run_approved
        with tempfile.TemporaryDirectory() as root:
            old = os.environ.get('QA_FAKE_SECRET')
            os.environ['QA_FAKE_SECRET'] = 'fake-secret'
            try:
                with open(Path(root) / 'fd', 'w') as f:
                    os.set_inheritable(f.fileno(), True)
                    code = "import os; assert 'QA_FAKE_SECRET' not in os.environ;\ntry: os.fstat(%d)\nexcept OSError: pass\nelse: raise SystemExit('fd inherited')" % f.fileno()
                    result = run_approved({'x': [sys.executable, '-c', code]}, 'x', root, 5)
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                if old is None:
                    os.environ.pop('QA_FAKE_SECRET', None)
                else:
                    os.environ['QA_FAKE_SECRET'] = old

if __name__ == '__main__':
    unittest.main()
