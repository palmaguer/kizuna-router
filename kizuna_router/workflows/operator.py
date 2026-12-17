#!/usr/bin/env python3
"""Operator-only QA and documentation gate; never grant this CLI to a model.

QA executes arbitrary code, including code able to modify files or use networks.
Review and control the manifest and test suite before acknowledging effects.
agentctl returns UTF-8 replacement-decoded output tails, not unlimited raw output.

Operator usage (do not expose this executable as an OpenCode model tool):
  python3 operator_workflow.py qa --workspace DIR --manifest TRUSTED.json --check NAME --ack-test-effects
  python3 operator_workflow.py docs --workspace DIR --patch PROPOSAL.diff --approve file.md --preimage-sha256 HASH
  Repeat the docs command with --apply only after reviewing the preview.
The hash is the SHA-256 of the entire reviewed preimage, obtained independently.
Only a single existing UTF-8 .md file per patch is accepted. Mode bits are
preserved; owner, ACLs, extended attributes and timestamps may not be preserved.
Detection of simultaneous writers and symlink replacement is best effort: there
is a race between checking and rename. Run only in a trusted, quiescent workspace;
this is not a sandbox or a security boundary against concurrent adversaries.
OpenCode remains read-only and must hand the proposal to a human operator.
"""
import argparse
import hashlib
import os
import re
import stat
import tempfile
import json
import sys
from pathlib import Path
from kizuna_router.runtime.controller import Failure
from kizuna_router.workflows.checks import run_check


def docs(args):
    # One file only: there is no portable atomic multi-file transaction.
    name = args.approve
    parts = name.split('/')
    if (not name.endswith('.md') or any(p in ('', '.', '..') for p in parts)
            or '\\' in name or '\x00' in name):
        raise ValueError('approval must be a relative Markdown path without traversal')
    root = args.workspace.absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError('workspace must be a non-symlink directory')
    path = root
    for part in parts:
        path = path / part
        if stat.S_ISLNK(path.lstat().st_mode):
            raise ValueError('symlinks are not allowed')
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError('target must be an existing regular file with one link')
    original = path.read_bytes()
    if hashlib.sha256(original).hexdigest() != args.preimage_sha256:
        raise ValueError('stale preimage or incorrect digest')
    old = original.decode('utf-8').splitlines(keepends=True)
    lines = args.patch.read_text(encoding='utf-8').splitlines(keepends=True)
    if len(lines) < 3 or lines[0] != '--- a/' + name + '\n' or lines[1] != '+++ b/' + name + '\n':
        raise ValueError('patch must name exactly the approved file')
    output, pos, i = [], 0, 2
    while i < len(lines):
        m = re.fullmatch(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: [^\n]*)?\n', lines[i])
        if not m:
            raise ValueError('malformed patch or multiple files')
        start, count, newstart, newcount = (int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1))
        index = start - 1 if count else start
        if index < pos or index > len(old):
            raise ValueError('invalid hunk position')
        output.extend(old[pos:index]); pos = index
        expected_new = len(output) + (1 if newcount else 0)
        if newstart != expected_new:
            raise ValueError('invalid new hunk position')
        i += 1
        removed = added = 0
        while i < len(lines) and lines[i][:1] in (' ', '+', '-'):
            line = lines[i]
            if not line.endswith('\n'):
                raise ValueError('incomplete patch line')
            if line[0] in ' -':
                if pos >= len(old) or old[pos] != line[1:]:
                    raise ValueError('stale hunk')
                pos += 1; removed += 1
            if line[0] in ' +':
                output.append(line[1:]); added += 1
            i += 1
        if removed != count or added != newcount:
            raise ValueError('hunk count mismatch')
    output.extend(old[pos:])
    updated = ''.join(output).encode('utf-8')
    if not args.apply:
        print('PREVIEW (no changes):')
        sys.stdout.write(''.join(lines))
        return
    fd, temp = tempfile.mkstemp(prefix='.operator-doc-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(updated)
            stream.flush()
            os.fchmod(stream.fileno(), stat.S_IMODE(st.st_mode))
            os.fsync(stream.fileno())
        # Best-effort race detection; not a compare-and-swap with rename.
        now = path.lstat()
        if (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_ctime_ns, now.st_size) != (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size) or path.read_bytes() != original:
            raise ValueError('target changed during preparation')
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    print('APPLIED ' + name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    qa = sub.add_parser('qa')
    qa.add_argument('--workspace', type=Path, required=True)
    qa.add_argument('--manifest', type=Path, required=True)
    qa.add_argument('--check', required=True)
    qa.add_argument('--ack-test-effects', action='store_true', required=True)
    doc = sub.add_parser('docs', help='preview or apply one approved Markdown diff')
    doc.add_argument('--workspace', type=Path, required=True)
    doc.add_argument('--patch', type=Path, required=True)
    doc.add_argument('--approve', required=True)
    doc.add_argument('--preimage-sha256', required=True)
    doc.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command == 'docs':
            docs(args)
            return 0
        result = run_check(args.workspace.resolve(), args.check, json.loads(args.manifest.read_text(encoding='utf-8')))
        print(json.dumps(result, ensure_ascii=True))
        code = result['exit_code']
        return min(255, code if code >= 0 else 128 - code)
    except (OSError, ValueError, Failure) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
