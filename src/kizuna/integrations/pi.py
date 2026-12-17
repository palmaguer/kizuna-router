"""Open Pi with the Kizuna runtime configuration and a session-local gateway."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from kizuna.config.runtime import load_runtime_settings
from kizuna.gateway.server import configured_gateway
from kizuna.runtime.backend import Failure


def models_config(base_url, models):
    return {'providers': {'kizuna': {
        'baseUrl': base_url,
        'apiKey': 'local',
        'api': 'openai-completions',
        'compat': {
            'supportsStore': False,
            'supportsDeveloperRole': False,
            'supportsReasoningEffort': False,
            'supportsStrictMode': False,
            'maxTokensField': 'max_completion_tokens',
        },
        'models': [
            {'id': model.tag, 'input': ['text'], 'reasoning': False,
             'contextWindow': model.context, 'maxTokens': max(1, min(2048, model.context // 4))}
            for model in models.values()
        ],
    }}}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='kizuna pi', description=__doc__,
        epilog='Kizuna can replace a configured heavy model during this session. '
               'Run it while other clients of the backend are idle.',
    )
    parser.add_argument('--config-file', type=Path, help='override the user runtime configuration')
    args = parser.parse_args(argv)
    try:
        settings = load_runtime_settings(args.config_file)
        executable = shutil.which('pi')
        if executable is None:
            raise Failure('Pi executable not found in PATH. Install Pi before running kizuna pi.')
        _, (_, models, roles) = settings
        coordinator = models[roles['coordinator']]
        with TemporaryDirectory(prefix='kizuna-pi-') as directory:
            with configured_gateway(settings, port=0, allow_unload=True) as gateway:
                base_url = f'http://127.0.0.1:{gateway.server_port}/v1'
                config = models_config(base_url, models)
                (Path(directory) / 'models.json').write_text(json.dumps(config, indent=2) + '\n',
                                                            encoding='utf-8')
                worker = Thread(target=gateway.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
                worker.start()
                try:
                    env = dict(os.environ)
                    env.pop('LM_API_TOKEN', None)
                    result = subprocess.run([
                        executable, '--agent-dir', directory, '--offline', '--no-session',
                        '--models', 'kizuna/*', '--provider', 'kizuna', '--model', coordinator.tag,
                    ], env=env)
                finally:
                    gateway.shutdown()
                    worker.join()
        return result.returncode if result.returncode >= 0 else 128 - result.returncode
    except KeyboardInterrupt:
        return 130
    except (Failure, OSError, ValueError) as exc:
        print(f'kizuna pi: {exc}', file=sys.stderr)
        return 1
