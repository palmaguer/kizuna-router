"""Opt-in macOS sandbox for explicitly approved QA commands.

This does not isolate against the invoking user, root, kernel vulnerabilities, or
other unsandboxed processes. Children may execute installed programs but inherit
the sandbox. Only the scratch directory is writable. Review the manifest and
workspace before calling; neither should be controlled by the test process.
"""
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile

from kizuna_router.workflows.checks import bounded_check

_SANDBOX = '/usr/bin/sandbox-exec'
_PROFILE = r'''(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "SCRATCH")))
(deny file-read* (subpath (param "HOME_DIR")))
(allow file-read* (subpath (param "WORKSPACE")) (subpath (param "SCRATCH")))
'''


def run_approved(manifest, name, workspace, timeout=30, bounded=False):
    """Run a named exact argv, returning CompletedProcess; failures are nonzero.

    The manifest is trusted caller-owned data, not supplied by the test. Output
    is text. No caller environment, standard input, or extra file descriptors are
    inherited. Timeouts return 124; setup errors return 125.
    """
    def failure(message, code=125):
        result = subprocess.CompletedProcess([], code, '', message)
        result.timed_out = False
        result.stdout_truncated = result.stderr_truncated = False
        return result

    try:
        argv = manifest[name]
        if not isinstance(argv, (list, tuple)) or not argv or not argv[0] or any(not isinstance(x, str) or '\0' in x for x in argv):
            raise ValueError('manifest entry must be a nonempty argv array')
        if not os.path.isabs(argv[0]):
            raise ValueError('executable must be an absolute path')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be finite and positive')
        workspace = Path(workspace).resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError('workspace must be a directory')
        if not os.path.isfile(_SANDBOX) or not os.access(_SANDBOX, os.X_OK):
            raise ValueError('macOS sandbox-exec unavailable')
        with tempfile.TemporaryDirectory(prefix='kizuna-qa-') as tmp:
            scratch = Path(tmp).resolve(strict=True)
            if scratch == workspace or workspace in scratch.parents:
                raise ValueError('scratch must be outside workspace')
            env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(scratch), 'TMPDIR': str(scratch), 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1', 'LANG': 'C.UTF-8'}
            command = [_SANDBOX, '-p', _PROFILE, '-D', 'SCRATCH='+str(scratch), '-D', 'WORKSPACE='+str(workspace), '-D', 'HOME_DIR='+str(Path.home().resolve()), '--'] + list(argv)
            if bounded:
                code, timed_out, (stdout, stderr), (out_truncated, err_truncated) = bounded_check(command, str(workspace), timeout, env=env)
                result = subprocess.CompletedProcess(list(argv), code, stdout, stderr)
                result.timed_out = timed_out
                result.stdout_truncated = out_truncated
                result.stderr_truncated = err_truncated
                return result
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                proc = subprocess.Popen(command, cwd=str(workspace), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True, start_new_session=True)
                try:
                    code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    code = 124
                finally:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
                out.seek(0); err.seek(0)
                stdout = out.read().decode('utf-8', 'replace')
                stderr = err.read().decode('utf-8', 'replace')
                if code == 124:
                    stderr += '\nQA command timed out\n'
                return subprocess.CompletedProcess(list(argv), code, stdout, stderr)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return failure('sandbox setup failed: ' + str(exc))
