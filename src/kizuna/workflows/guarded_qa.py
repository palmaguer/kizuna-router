#!/usr/bin/env python3
"""Operator-only approved QA runner; not a sandbox or an OpenCode integration."""
import argparse
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

NOTICE = ('Approved tests execute as the operator and can modify files, access secrets, '
          'spawn processes, or cause external effects; this runner is not a sandbox.')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate manifest key: ' + key)
        result[key] = value
    return result


def run(workspace, manifest, check):
    if not workspace.is_absolute() or not workspace.is_dir():
        raise ValueError('workspace must be an absolute existing directory')
    data = json.loads(manifest.read_text(encoding='utf-8'), object_pairs_hook=unique_object)
    if not isinstance(data, dict) or set(data) != {'checks'} or not isinstance(data['checks'], dict):
        raise ValueError('invalid manifest')
    entry = data['checks'].get(check)
    if not isinstance(entry, dict) or set(entry) != {'argv', 'timeout'}:
        raise ValueError('check is not approved or is invalid')
    argv, timeout = entry['argv'], entry['timeout']
    if (not isinstance(argv, list) or not argv or
            any(not isinstance(x, str) or '\x00' in x for x in argv) or
            not argv[0] or type(timeout) not in (int, float) or
            not math.isfinite(timeout) or not 0 < timeout <= 3600):
        raise ValueError('invalid argv or timeout')
    print(NOTICE, file=sys.stderr, flush=True)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(argv, cwd=str(workspace), stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, start_new_session=True)
        timed_out = False
        try:
            code = proc.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            code = proc.wait()
            if isinstance(exc, KeyboardInterrupt):
                raise
        def tail(stream):
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - 16384))
            return stream.read().decode('utf-8', 'replace'), size > 16384
        stdout, stdout_truncated = tail(out)
        stderr, stderr_truncated = tail(err)
    return {'check': check, 'argv': argv, 'workspace': str(workspace),
            'exit_code': code, 'timed_out': timed_out, 'notice': NOTICE,
            'stdout': stdout, 'stderr': stderr, 'stdout_truncated': stdout_truncated,
            'stderr_truncated': stderr_truncated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--acknowledge-effects', action='store_true', required=True,
                        help='confirm approved tests can have external effects')
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True, help='operator-trusted manifest')
    parser.add_argument('check')
    args = parser.parse_args()
    try:
        report = run(args.workspace, args.manifest, args.check)
    except (OSError, ValueError) as exc:
        print('kizuna-guarded-qa: ' + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 0 if report['exit_code'] == 0 and not report['timed_out'] else 1


if __name__ == '__main__':
    sys.exit(main())
