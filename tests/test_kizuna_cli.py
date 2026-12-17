import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kizuna.cli import main as kizuna_cli


class FacadeTests(unittest.TestCase):
    def test_models_dispatch_preserves_arguments_and_exit_code(self):
        with mock.patch.object(kizuna_cli, 'import_module') as load:
            load.return_value.main.return_value = 17
            self.assertEqual(kizuna_cli.main(['models', '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:11434']), 17)
            load.assert_called_once_with('kizuna.config.commands')
            load.return_value.main.assert_called_once_with(
                ['discover', '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:11434'])

    def test_refuses_relative_paths_and_unsupported_clients(self):
        with mock.patch.object(kizuna_cli, 'import_module') as load:
            for args in (['init', '--config', 'relative'], ['install', 'opencode', '--destination=relative'], ['uninstall', 'generic'], ['install', 'opencode', '--dest', 'relative'], ['init', '--conf=relative']):
                self.assertEqual(kizuna_cli.main(args), 2)
            load.assert_not_called()

    def test_dispatch_clients_and_config_preserves_exact_args(self):
        cases = [(['init', '--config', '/tmp/a', '--dry-run'], 'kizuna.config.commands', ['setup', '--config', '/tmp/a', '--dry-run']),
                 (['config', 'set-role', '--config=/tmp/a', '--role', 'qa', '--profile', 'p'], 'kizuna.config.commands', ['set-role', '--config=/tmp/a', '--role', 'qa', '--profile', 'p']),
                 (['install', 'codex', '--destination', '/tmp/a', '--dry-run'], 'kizuna.integrations.codex', ['install', '--destination', '/tmp/a', '--dry-run']),
                 (['uninstall', 'opencode', '--destination', '/tmp/a'], 'kizuna.integrations.opencode', ['uninstall', '--destination', '/tmp/a']),
                 (['install', 'claude', '--destination', '/tmp/a', '--dry-run'], 'kizuna.integrations.claude', ['install', '--destination', '/tmp/a', '--dry-run']),
                 (['uninstall', 'claude', '--destination', '/tmp/a'], 'kizuna.integrations.claude', ['uninstall', '--destination', '/tmp/a'])]
        with mock.patch.object(kizuna_cli, 'import_module') as load:
            load.return_value.main.return_value = 0
            for args, module, forwarded in cases:
                self.assertEqual(kizuna_cli.main(args), 0)
                self.assertEqual(load.call_args.args, (module,))
                self.assertEqual(load.return_value.main.call_args.args, (forwarded,))

    def test_init_and_opencode_dry_run_and_collision(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / 'runtime.json'
            project = Path(d) / 'project'
            project.mkdir()
            def cli(*args):
                return subprocess.run([str(Path(sys.executable).parent / 'kizuna'), *map(str, args)],
                                      cwd=project, capture_output=True, text=True)
            init = ['init', '--config', config, '--provider', 'ollama', '--endpoint', 'http://127.0.0.1:11434', '--model', 'example', '--weight', 'light', '--context', '4096']
            for role in ('coordinator', 'architect', 'developer', 'qa', 'docs'):
                init += ['--role', role]
            result = cli(*init)
            self.assertEqual(result.returncode, 0, result.stderr)
            original = config.read_bytes()
            self.assertNotEqual(cli(*init).returncode, 0)
            self.assertEqual(config.read_bytes(), original)
            install = ['install', 'opencode', '--destination', project, '--gateway', 'http://127.0.0.1:11435/v1', '--config-file', config]
            result = cli(*install, '--dry-run')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['model'], 'kizuna/example')
            self.assertEqual(list(project.iterdir()), [])
            (project / 'opencode.json').write_text('do not overwrite')
            self.assertNotEqual(cli(*install).returncode, 0)
            self.assertEqual((project / 'opencode.json').read_text(), 'do not overwrite')


if __name__ == '__main__':
    unittest.main()
