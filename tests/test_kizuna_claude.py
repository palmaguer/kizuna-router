import json
import pathlib
import tempfile
import unittest

from kizuna_router.integrations import claude as kizuna_claude


class ClaudeAdapterTests(unittest.TestCase):
    def test_canonical_role_models_and_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'runtime.json'
            path.write_text(json.dumps({'providers': {
                'light': {'type':'ollama', 'endpoint':'http://127.0.0.1:11434', 'model':'light:local', 'weight':'light', 'context':8192},
                'heavy': {'type':'ollama', 'endpoint':'http://127.0.0.1:11434', 'model':'heavy:local', 'weight':'heavy', 'context':16384}},
                'roles': {'coordinator':'light', 'architect':'heavy', 'developer':'heavy', 'qa':'light', 'docs':'light'}}))
            result = kizuna_claude.generate(path, 'http://127.0.0.1:11436')
            self.assertEqual(result['model'], 'light:local')
            self.assertEqual(result['agents']['developer']['model'], 'heavy:local')
            self.assertEqual(result['agents']['qa']['model'], 'light:local')
            with self.assertRaises(ValueError):
                kizuna_claude.generate(path, 'https://example.com')
