"""Execution and output capture for approved QA checks."""

import contextlib
import math
import os
import selectors
import signal
import subprocess
import tempfile
import time

from kizuna_router.runtime.controller import Failure


def output_tail(file):
    end = file.seek(0, os.SEEK_END)
    file.seek(max(0, end - 16384))
    return file.read().decode('utf-8', 'replace'), end > 16384


def bounded_check(argv, workspace, timeout, env=None):
    tails = [bytearray(), bytearray()]
    truncated = [False, False]
    with subprocess.Popen(argv, cwd=workspace, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True, env=env, close_fds=True) as proc:
        deadline = time.monotonic() + timeout
        timed_out = False
        try:
            with selectors.DefaultSelector() as selector:
                for i, stream in enumerate((proc.stdout, proc.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, i)
                while selector.get_map() or proc.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 and proc.poll() is None:
                        timed_out = True
                        with contextlib.suppress(ProcessLookupError):
                            os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    events = selector.select(0 if proc.poll() is not None else min(max(remaining, 0), 0.1))
                    for key, _ in events:
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        tail = tails[key.data]
                        tail.extend(chunk)
                        if len(tail) > 16384:
                            truncated[key.data] = True
                            del tail[:-16384]
                    # Do not wait for descendants that inherited the pipe after the leader exits.
                    if proc.poll() is not None and (not events or time.monotonic() >= deadline):
                        break
                code = 124 if timed_out else proc.wait()
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise
    return code, timed_out, [x.decode('utf-8', 'replace') for x in tails], truncated


def run_check(workspace, check, manifest, bounded_output=False):
    if not isinstance(manifest, dict) or check not in manifest:
        raise Failure(f'{check!r} is not in the trusted manifest')
    if not workspace.is_dir():
        raise Failure(f'not a workspace directory: {workspace}')
    entry = manifest[check]
    if not isinstance(entry, dict):
        raise Failure(f'{check}: invalid check')
    argv = entry.get('argv')
    timeout = entry.get('timeout', 300)
    if (not isinstance(argv, list) or not argv or
            any(not isinstance(s, str) or '\x00' in s for s in argv) or not argv[0] or
            type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3600):
        raise Failure(f'{check}: invalid argv or timeout')
    if bounded_output:
        code, timed_out, (out, err), (out_truncated, err_truncated) = bounded_check(argv, workspace, timeout)
        return {'check': check, 'argv': argv, 'workspace': str(workspace), 'exit_code': code,
                'ok': code == 0, 'timed_out': timed_out, 'stdout': out, 'stderr': err,
                'stdout_truncated': out_truncated, 'stderr_truncated': err_truncated}
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(argv, cwd=workspace, stdin=subprocess.DEVNULL,
                              stdout=stdout, stderr=stderr, start_new_session=True) as proc:
            timed_out = False
            try:
                code = proc.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                if isinstance(exc, KeyboardInterrupt):
                    raise
                timed_out, code = True, 124
        out, out_truncated = output_tail(stdout)
        err, err_truncated = output_tail(stderr)
    return {'check': check, 'argv': argv, 'workspace': str(workspace), 'exit_code': code,
            'ok': code == 0, 'timed_out': timed_out, 'stdout': out, 'stderr': err,
            'stdout_truncated': out_truncated, 'stderr_truncated': err_truncated}
