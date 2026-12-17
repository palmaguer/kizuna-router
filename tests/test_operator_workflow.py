import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path



class OperatorWorkflowTests(unittest.TestCase):
    def test_docs_preview_and_apply_existing_markdown(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            target = root / 'guide.md'
            target.write_text('old\n')
            patch = root / 'change.diff'
            patch.write_text('--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+new\n')
            cmd = [sys.executable, '-m', 'kizuna.workflows.operator', 'docs', '--workspace', d, '--patch', str(patch), '--approve', 'guide.md', '--preimage-sha256', hashlib.sha256(b'old\n').hexdigest()]
            preview = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertEqual(target.read_text(), 'old\n')
            applied = subprocess.run(cmd + ['--apply'], capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual(target.read_text(), 'new\n')

    def test_rejects_symlinked_workspace(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'real'
            root.mkdir()
            (root / 'guide.md').write_text('old\n')
            link = Path(d) / 'linked'
            link.symlink_to(root, target_is_directory=True)
            patch = Path(d) / 'change.diff'
            patch.write_text('--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+new\n')
            result = subprocess.run([sys.executable, '-m', 'kizuna.workflows.operator', 'docs', '--workspace', str(link), '--patch', str(patch), '--approve', 'guide.md', '--preimage-sha256', hashlib.sha256(b'old\n').hexdigest(), '--apply'], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / 'guide.md').read_text(), 'old\n')

    def test_rejects_unsafe_stale_malformed_and_multifile_patches(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'guide.md').write_text('old\n')
            (root / 'code.py').write_text('old\n')
            (root / 'alias.md').symlink_to(root / 'guide.md')
            patch = root / 'change.diff'
            digest = hashlib.sha256(b'old\n').hexdigest()
            cases = [
                ('code.py', '--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-old\n+new\n', digest),
                ('../guide.md', '--- a/../guide.md\n+++ b/../guide.md\n@@ -1 +1 @@\n-old\n+new\n', digest),
                ('alias.md', '--- a/alias.md\n+++ b/alias.md\n@@ -1 +1 @@\n-old\n+new\n', digest),
                ('guide.md', '--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+new\n', '0' * 64),
                ('guide.md', '--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-wrong\n+new\n', digest),
                ('guide.md', '--- a/guide.md\n+++ b/guide.md\n@@ nonsense\n', digest),
                ('guide.md', '--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+new\n--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-old\n+new\n', digest),
            ]
            for name, diff, sha in cases:
                with self.subTest(name=name, diff=diff):
                    patch.write_text(diff)
                    cmd = [sys.executable, '-m', 'kizuna.workflows.operator', 'docs', '--workspace', d, '--patch', str(patch), '--approve', name, '--preimage-sha256', sha, '--apply']
                    result = subprocess.run(cmd, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertEqual((root / 'guide.md').read_text(), 'old\n')
                    self.assertEqual((root / 'code.py').read_text(), 'old\n')

    def test_qa_requires_ack_and_propagates_actual_result(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = root / 'checks.json'
            manifest.write_text(json.dumps({'suite': {'argv': [sys.executable, '-c', "print('actual-output'); raise SystemExit(7)"]}}))
            cmd = [sys.executable, '-m', 'kizuna.workflows.operator', 'qa', '--workspace', d, '--manifest', str(manifest), '--check', 'suite']
            denied = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(denied.returncode, 0)
            result = subprocess.run(cmd + ['--ack-test-effects'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(json.loads(result.stdout)['stdout'], 'actual-output\n')
