import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kizuna_router.integrations import opencode as adapter

FIXTURE = pathlib.Path(__file__).parent / 'fixtures' / 'canonical-switch.json'


class AdapterTests(unittest.TestCase):
    def test_cli_installs_explicit_canonical_model_assignments(self):
        data = {'providers': {
            'small': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'custom/small:3b', 'weight': 'light', 'context': 6144},
            'large': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'custom/large:27b', 'weight': 'heavy', 'context': 24576}},
            'roles': {'coordinator': 'small', 'architect': 'large', 'developer': 'large', 'qa': 'small', 'docs': 'small'}}
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            source = path / 'canonical.json'
            source.write_text(json.dumps(data))
            proc = subprocess.run([sys.executable, '-m', 'kizuna_router.integrations.opencode',
                                   'install', '--destination', d,
                                   '--gateway', 'http://127.0.0.1:11435/v1', '--config-file', str(source)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads((path / 'opencode.json').read_text())
            self.assertEqual(set(result['provider']['kizuna']['models']), {'custom/small:3b', 'custom/large:27b'})
            for role, profile in data['roles'].items():
                model = data['providers'][profile]
                self.assertEqual(result['agent'][role]['model'], 'kizuna/' + model['model'])
                self.assertEqual(result['provider']['kizuna']['models'][model['model']]['limit']['context'], model['context'])
                self.assertEqual(result['agent'][role]['prompt'], adapter.PROMPTS[role])

    def test_rejects_invalid_canonical_config_without_writing(self):
        data = {'providers': {'local': {'type': 'ollama', 'endpoint': 'http://127.0.0.1:11434',
                                          'model': 'custom:3b', 'weight': 'light', 'context': 6144}},
                'roles': dict.fromkeys(adapter.ROLES, 'local')}
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            source = path / 'canonical.json'
            for change in ('openai', 'anthropic', 'unknown-role', 'invalid-context'):
                item = json.loads(json.dumps(data))
                if change in ('openai', 'anthropic'):
                    item['providers']['local']['type'] = change
                elif change == 'unknown-role':
                    item['roles']['qa'] = 'missing'
                else:
                    item['providers']['local']['context'] = 0
                source.write_text(json.dumps(item))
                proc = subprocess.run([sys.executable, '-m', 'kizuna_router.integrations.opencode',
                                       'install', '--destination', d,
                                       '--gateway', 'http://127.0.0.1:11435/v1', '--config-file', str(source)],
                                      capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0, change)
                self.assertFalse((path / 'opencode.json').exists())
                self.assertFalse((path / adapter.RECEIPT).exists())

    def test_generated_roles_route_canonical_tags_to_gateway(self):
        canonical = json.loads(FIXTURE.read_text())
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {'XDG_CONFIG_HOME': d}):
            path = pathlib.Path(d) / 'kizuna' / 'runtime.json'
            path.parent.mkdir()
            path.write_text(FIXTURE.read_text())
            config = adapter.generate('http://127.0.0.1:11435/v1')
        self.assertEqual(config['enabled_providers'], ['kizuna'])
        self.assertEqual(config['provider']['kizuna']['options']['baseURL'], 'http://127.0.0.1:11435/v1')
        for role in ('coordinator', 'architect', 'developer', 'qa', 'docs'):
            model = canonical['providers'][canonical['roles'][role]]
            agent = config['agent'][role]
            self.assertEqual(agent['model'], 'kizuna/' + model['model'])
            self.assertTrue(agent['prompt'])
            self.assertEqual(agent['permission']['bash'], 'deny')
            self.assertEqual(agent['permission']['edit'], 'allow' if role == 'developer' else 'deny')
            self.assertEqual(agent['permission']['*'], 'deny')
            self.assertEqual(agent['permission']['read'], 'allow')
            self.assertEqual(agent['permission']['task'], 'allow' if role == 'coordinator' else 'deny')
            self.assertEqual(config['provider']['kizuna']['models'][model['model']]['limit']['context'], model['context'])
        self.assertTrue(config['agent']['general']['disable'])
        self.assertTrue(config['agent']['explore']['disable'])
        self.assertIn('edit', config['agent']['developer']['prompt'].lower())
        self.assertIn('approved', config['agent']['qa']['prompt'].lower())

    def test_install_dry_run_collision_and_safe_uninstall(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            adapter.install(path, 'http://127.0.0.1:11435/v1', dry_run=True, config_file=FIXTURE)
            self.assertEqual(list(path.iterdir()), [])
            adapter.install(path, 'http://127.0.0.1:11435/v1', config_file=FIXTURE)
            with self.assertRaises(FileExistsError):
                adapter.install(path, 'http://127.0.0.1:11435/v1', config_file=FIXTURE)
            config = path / 'opencode.json'
            original = config.read_text()
            config.write_text(original + ' ')
            with self.assertRaises(ValueError):
                adapter.uninstall(path)
            config.write_text(original)
            adapter.uninstall(path)
            self.assertEqual(list(path.iterdir()), [])

    def test_rejects_unsafe_gateway_and_alternate_config_collision(self):
        for endpoint in ('http://example.com:11435/v1', 'http://127.0.0.1:11434/v1', 'http://127.0.0.1:11435/other', 'http://127.0.0.1:11435/v1?x=1'):
            with self.assertRaises(ValueError):
                adapter.generate(endpoint)
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)
            (path / 'opencode.jsonc').write_text('{}')
            with self.assertRaises(FileExistsError):
                adapter.install(path, 'http://127.0.0.1:11435/v1', config_file=FIXTURE)
