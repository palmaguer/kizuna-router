"""Shared lifecycle for interactive clients backed by a temporary gateway."""

import argparse
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from kizuna.config.runtime import load_runtime_settings
from kizuna.gateway.server import configured_gateway
from kizuna.runtime.backend import Failure


@contextmanager
def serving(server):
    with server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def launch(client, prepare, argv=None):
    parser = argparse.ArgumentParser(
        prog=f'kizuna {client}', description=f'Open {client} with a temporary local gateway.',
        epilog='Kizuna can replace a configured heavy model during this session. '
               'Run it while other clients of the backend are idle.',
    )
    parser.add_argument('--config-file', type=Path, help='override the user runtime configuration')
    args = parser.parse_args(argv)
    try:
        settings = load_runtime_settings(args.config_file)
        executable = shutil.which(client)
        if executable is None:
            raise Failure(f'{client} executable not found in PATH')
        _, (_, models, roles) = settings
        env = dict(os.environ)
        env.pop('LM_API_TOKEN', None)
        with TemporaryDirectory(prefix=f'kizuna-{client}-') as directory, ExitStack() as stack:
            gateway = stack.enter_context(serving(configured_gateway(settings, port=0, allow_unload=True)))
            base_url = f'http://127.0.0.1:{gateway.server_port}/v1'
            command, env = prepare(executable, Path(directory), base_url, (models, roles), env, stack)
            code = subprocess.run(command, env=env).returncode
        return code if code >= 0 else 128 - code
    except KeyboardInterrupt:
        return 130
    except (Failure, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'kizuna {client}: {exc}', file=sys.stderr)
        return 1
