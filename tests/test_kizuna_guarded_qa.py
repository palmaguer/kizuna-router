import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'kizuna_guarded_qa.py'


class GuardedQATest(unittest.TestCase):
    def test_approved_check_reports_real_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            manifest = workspace / 'manifest.json'
            manifest.write_text(json.dumps({'checks': {'approved': {
                'argv': [sys.executable, '-c', 'import sys; sys.exit(37)'],
                'timeout': 2}}}))
            proc = subprocess.run([sys.executable, str(SCRIPT), '--acknowledge-effects', '--workspace', tmp,
                                   '--manifest', str(manifest), 'approved'],
                                  text=True, capture_output=True)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report['exit_code'], 37)
            self.assertFalse(report['timed_out'])
            self.assertIn('external', report['notice'].lower())


    def test_requires_effects_acknowledgement_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            marker = workspace / 'marker'
            manifest = workspace / 'manifest.json'
            manifest.write_text(json.dumps({'checks': {'approved': {
                'argv': [sys.executable, '-c', 'open("marker", "w").write("ran")'],
                'timeout': 2}}}))
            proc = subprocess.run([sys.executable, str(SCRIPT), '--workspace', tmp,
                                   '--manifest', str(manifest), 'approved'],
                                  text=True, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(marker.exists())


    def test_duplicate_check_names_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / 'marker'
            manifest = Path(tmp) / 'manifest.json'
            entry = json.dumps({'argv': [sys.executable, '-c',
                                        'open("marker", "w").write("ran")'], 'timeout': 2})
            manifest.write_text('{"checks":{"approved":' + entry + ',"approved":' + entry + '}}')
            proc = subprocess.run([sys.executable, str(SCRIPT), '--acknowledge-effects',
                                   '--workspace', tmp, '--manifest', str(manifest), 'approved'],
                                  text=True, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
