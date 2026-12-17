"""Local Ollama role routing and a single-heavy-model lifecycle guard."""

import argparse
import contextlib
import fcntl
import json
import math
import os
import signal
import selectors
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / '.local' / 'state' / 'yama-agents'
LANES = ('heavy', 'light')  # Switches always acquire both in this order.
KEEP_ALIVE = '30m'
MAX_INPUT = 1024 * 1024
DISPATCH = {'architecture': 'architect', 'development': 'developer',
            'development-fast': 'developer-fast', 'documentation': 'docs'}


class Failure(Exception):
    pass


@dataclass(frozen=True)
class Model:
    tag: str
    context: int
    lane: str


class Ollama:
    def __init__(self, base='http://127.0.0.1:11434'):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, endpoint, payload=None):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = urllib.request.Request(self.base + endpoint, data=data,
                                         headers={'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=600 if data is not None else 5) as resp:
                body = json.loads(resp.read(16 * MAX_INPUT + 1))
        except urllib.error.HTTPError as exc:
            with exc:
                detail = exc.read(1024).decode('utf-8', 'replace')
            raise Failure(f'Ollama {endpoint} HTTP {exc.code}: {detail}') from exc
        except (OSError, ValueError) as exc:
            raise Failure(f'Ollama {endpoint}: {exc}') from exc
        if not isinstance(body, dict) or 'error' in body:
            raise Failure(f'Ollama {endpoint}: invalid response or API error: {body!r}')
        return body

    def inventory(self, endpoint):
        items = self.request(endpoint).get('models')
        if not isinstance(items, list):
            raise Failure(f'Ollama {endpoint}: missing model list')
        result = {}
        for item in items:
            if not isinstance(item, dict):
                raise Failure(f'Ollama {endpoint}: invalid inventory row')
            tag, digest = item.get('model'), item.get('digest')
            context = item.get('context_length')
            if (not isinstance(tag, str) or not tag or tag in result or
                    not isinstance(digest, str) or not digest or
                    (endpoint == '/api/ps' and type(context) is not int)):
                raise Failure(f'Ollama {endpoint}: missing or ambiguous model identity/context')
            result[tag] = (digest, context) if endpoint == '/api/ps' else digest
        return result

    def tags(self):
        return self.inventory('/api/tags')

    def resident(self):
        return self.inventory('/api/ps')

    def change(self, model, keep_alive):
        payload = {'model': model.tag, 'prompt': '', 'stream': False,
                   'keep_alive': keep_alive}
        if keep_alive:
            payload['options'] = {'num_ctx': model.context}
        return self.request('/api/generate', payload)

    def chat(self, model, messages, think):
        payload = {'model': model.tag, 'messages': messages, 'stream': False,
                   'keep_alive': KEEP_ALIVE,
                   'options': {'num_ctx': model.context, 'num_predict': 4096}}
        if think is not None:
            payload['think'] = think
        return self.request('/api/chat', payload)


class Controller:
    def __init__(self, runtime, state, models, roles, wait=45):
        self.api = runtime
        self.state = state
        self.models = models
        self.by_tag = {m.tag: m for m in models.values()}
        self.light = next(m for m in models.values() if m.lane == 'light')
        self.roles = roles
        self.wait = wait

    def marker(self, lane):
        return self.state / f'{lane}.pending'

    def ensure_state(self):
        self.state.mkdir(parents=True, mode=0o700, exist_ok=True)
        mode = self.state.lstat()
        if (not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or
                stat.S_IMODE(mode.st_mode) & 0o077):
            raise Failure(f'state directory must be private and owned by you: {self.state}')

    @contextlib.contextmanager
    def lease(self, lanes):
        self.ensure_state()
        with contextlib.ExitStack() as stack:
            for lane in lanes:
                fd = os.open(self.state / f'{lane}.lock',
                             os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                stack.callback(os.close, fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise Failure(f'{lane} lane busy; wait for the current command to finish') from exc
            yield

    def require_clear(self, lanes):
        for lane in lanes:
            if self.marker(lane).exists():
                raise Failure(f'{lane} lane has an incomplete operation; inspect status and '
                              'use agentctl recover --confirm-idle only once Ollama is idle')

    @contextlib.contextmanager
    def pending(self, lane, action, tag):
        marker = self.marker(lane)
        with marker.open('x', encoding='utf-8') as file:
            json.dump({'pid': os.getpid(), 'action': action, 'tag': tag,
                       'at_unix': time.time()}, file)
        yield  # Keep the marker on a crash, interruption, or unverified response.
        marker.unlink()

    def recover(self):
        with self.lease(LANES):
            loaded = self.api.resident()
            cleared = [lane for lane in LANES if self.marker(lane).exists()]
            for lane in cleared:
                self.marker(lane).unlink()
            return {'cleared': cleared, 'resident': sorted(loaded)}

    def status(self):
        installed = self.api.tags()
        loaded = self.api.resident()
        pending = {}
        for lane in LANES:
            try:
                pending[lane] = json.loads(self.marker(lane).read_text(encoding='utf-8'))
            except FileNotFoundError:
                pass
            except ValueError:
                pending[lane] = {'details': 'incomplete marker'}
        return {
            'profiles': {name: {'tag': model.tag, 'context': model.context,
                                'lane': model.lane, 'installed': model.tag in installed}
                         for name, model in self.models.items()},
            'roles': self.roles,
            'resident': {tag: {'digest': identity[0], 'context': identity[1],
                               'managed': tag in self.by_tag}
                         for tag, identity in loaded.items()},
            'uncertain': list(pending), 'pending': pending,
        }

    def checked_resident(self, installed):
        loaded = self.api.resident()
        unknown = loaded.keys() - self.by_tag.keys()
        if unknown:
            raise Failure(f'unmanaged resident model(s): {", ".join(sorted(unknown))}; '
                          'do not alter them with this tool')
        if sum(self.by_tag[tag].lane == 'heavy' for tag in loaded) > 1:
            raise Failure('more than one heavy model resident; resolve that outside this tool')
        for tag, (digest, _) in loaded.items():
            if digest != installed.get(tag):
                raise Failure(f'{tag}: resident digest does not match installed tag')
        return loaded

    @staticmethod
    def require_model(model, loaded):
        if model.tag not in loaded:
            raise Failure(f'{model.tag} is not resident; run model-switch for its profile')
        _, context = loaded[model.tag]
        if context != model.context:
            raise Failure(f'{model.tag}: resident context {context}, expected {model.context}; '
                          'allow it to expire or stop it manually once idle')

    @staticmethod
    def check_response(reply, model):
        if reply.get('model') != model.tag:
            raise Failure(f'{model.tag}: unexpected response model {reply.get("model")!r}')
        if reply.get('done') is not True:
            raise Failure(f'{model.tag}: Ollama did not return a complete response')

    def wait_for(self, installed, accepts, error):
        end = time.monotonic() + self.wait
        while True:
            loaded = self.checked_resident(installed)
            if accepts(loaded):
                return loaded
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise Failure(error)
            time.sleep(min(0.25, remaining))

    def change(self, model, installed, expected):
        # expected is the exact set we must observe, excluding/including model as appropriate.
        loading = model.tag in expected
        action = 'load' if loading else 'stop'
        with self.pending(model.lane, action, model.tag):
            reply = self.api.change(model, KEEP_ALIVE if loading else 0)
            self.check_response(reply, model)
            error = (f'{model.tag} or its expected companion is not resident, or context differs'
                     if loading else f'{model.tag} did not unload or its companion changed')
            return self.wait_for(installed,
                                 lambda loaded: loaded.keys() == expected and
                                 (not loading or loaded[model.tag][1] == model.context), error)

    def switch_locked(self, profile, allow_unload, heavy_first=False, *, allow_missing_light=False):
        self.require_clear(LANES)
        target = self.models[profile]
        installed = self.api.tags()
        light_available = self.light.tag in installed
        required = (target,) if allow_missing_light and not light_available else (self.light, target)
        for model in required:
            if model.tag not in installed:
                raise Failure(f'{model.tag} is not installed; no models were changed')
        loaded = self.checked_resident(installed)
        before = sorted(loaded)
        heavy = next((tag for tag in loaded if self.by_tag[tag].lane == 'heavy'), None)
        light_mismatch = (self.light.tag in loaded and
                          loaded[self.light.tag][1] != self.light.context)
        target_mismatch = (target.tag in loaded and
                           loaded[target.tag][1] != target.context)
        if (light_mismatch or target_mismatch) and not allow_unload:
            model = self.light if light_mismatch else target
            raise Failure(f'{model.tag}: resident context differs; use --allow-unload only '
                          'after confirming that no external client is using it')
        actions = []
        # A heavy reload must begin without the light resident, even on the
        # legacy light-first path. Every stop/load is independently verified.
        reload_heavy = target.lane == 'heavy' and target_mismatch
        if light_mismatch and target.lane == 'heavy':
            heavy_first = True
        if self.light.tag in loaded and (light_mismatch or reload_heavy):
            loaded = self.change(self.light, installed, loaded.keys() - {self.light.tag})
            actions.append({'stop': self.light.tag})
        if reload_heavy:
            loaded = self.change(target, installed, loaded.keys() - {target.tag})
            actions.append({'stop': target.tag})
            heavy_first = True
        if (heavy_first and target.lane == 'heavy' and target.tag not in loaded
                and self.light.tag in loaded):
            if not allow_unload:
                raise Failure(f'{self.light.tag} is resident; use --allow-unload after confirming '
                              'that no external client is using it')
            loaded = self.change(self.light, installed, loaded.keys() - {self.light.tag})
            actions.append({'stop': self.light.tag})
        if target.lane == 'heavy' and heavy and heavy != target.tag:
            if not allow_unload:
                raise Failure(f'{heavy} is resident; use --allow-unload after confirming '
                              'that no external client is using it')
            loaded = self.change(self.by_tag[heavy], installed, loaded.keys() - {heavy})
            actions.append({'stop': heavy})
        if heavy_first and target.lane == 'heavy' and target.tag not in loaded:
            loaded = self.change(target, installed, loaded.keys() | {target.tag})
            actions.append({'load': target.tag})
        if light_available and self.light.tag not in loaded:
            loaded = self.change(self.light, installed, loaded.keys() | {self.light.tag})
            actions.append({'load': self.light.tag})
        if target.tag not in loaded:
            loaded = self.change(target, installed, loaded.keys() | {target.tag})
            actions.append({'load': target.tag})
        if light_available:
            self.require_model(self.light, loaded)
        self.require_model(target, loaded)
        return {'profile': profile, 'model': target.tag, 'context': target.context,
                'digest': installed[target.tag], 'previous_heavy': heavy,
                'before': before, 'resident': sorted(loaded), 'actions': actions}

    def switch(self, profile, allow_unload=False):
        with self.lease(LANES):
            return self.switch_locked(profile, allow_unload)

    def run(self, role, system, task, think=None, prepare=False, allow_unload=False):
        profile = self.roles[role]
        model = self.models[profile]
        with self.lease(LANES if prepare else (model.lane,)):
            transition = self.switch_locked(profile, allow_unload) if prepare else None
            self.require_clear((model.lane,))
            installed = self.api.tags()
            if model.tag not in installed:
                raise Failure(f'{model.tag} is not installed')
            loaded = self.checked_resident(installed)
            self.require_model(model, loaded)
            self.require_model(self.light, loaded)
            with self.pending(model.lane, 'chat', model.tag):
                reply = self.api.chat(model, [{'role': 'system', 'content': system},
                                              {'role': 'user', 'content': task}], think)
                self.check_response(reply, model)
                current = self.checked_resident(installed)
                self.require_model(model, current)
                self.require_model(self.light, current)
            message = reply.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                raise Failure(f'{model.tag}: no usable response content')
            return {'role': role, 'profile': profile, 'requested_model': model.tag,
                    'response_model': reply['model'], 'digest': installed[model.tag],
                    'context': model.context, 'finish_reason': reply.get('done_reason'),
                    'eval_count': reply.get('eval_count'), 'total_duration_ns': reply.get('total_duration'),
                    'transition': transition, 'content': content}


def read_text(path):
    with path.open('rb') as file:
        raw = file.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise Failure(f'file exceeds 1 MiB: {path}')
    return raw.decode('utf-8')


def load_config():
    config = json.loads(read_text(ROOT / 'profiles.json'))
    models = {name: Model(**fields) for name, fields in config['models'].items()}
    roles = config['roles']
    if (len({m.tag for m in models.values()}) != len(models) or
            sum(m.lane == 'light' for m in models.values()) != 1 or
            any(m.lane not in LANES or type(m.context) is not int or m.context <= 0 or
                not isinstance(m.tag, str) or ':' not in m.tag or m.tag.endswith('-cloud')
                for m in models.values()) or
            any(r['profile'] not in models or Path(r['prompt']).name != r['prompt']
                for r in roles.values())):
        raise Failure('invalid profiles.json')
    return models, roles


def approved_handoff(report, action, coordinator_tag):
    if action not in DISPATCH:
        raise Failure(f'{action}: not dispatchable; QA and approval are operator actions')
    if (not isinstance(report, dict) or report.get('role') != 'coordinator' or
            report.get('requested_model') != coordinator_tag or
            report.get('response_model') != coordinator_tag or
            report.get('finish_reason') != 'stop' or not isinstance(report.get('content'), str)):
        raise Failure('expected a completed report from the configured coordinator')
    try:
        proposal = json.loads(report['content'])
    except ValueError as exc:
        raise Failure('invalid coordinator handoff: expected plain JSON') from exc
    text_fields = ('phase', 'next_action', 'task', 'reason')
    if (not isinstance(proposal, dict) or
            any(not isinstance(proposal.get(k), str) or not proposal[k].strip() for k in text_fields) or
            not isinstance(proposal.get('acceptance_criteria'), list) or
            any(not isinstance(k, str) or not k.strip() for k in proposal['acceptance_criteria'])):
        raise Failure('invalid coordinator handoff: missing or malformed fields')
    if proposal['next_action'] != action:
        raise Failure(f'approval does not match the coordinator proposal ({proposal["next_action"]!r})')
    handoff = {key: proposal[key] for key in ('phase', 'task', 'acceptance_criteria')}
    return DISPATCH[action], json.dumps(handoff, ensure_ascii=False, indent=2)


def add_run_options(parser):
    parser.add_argument('--context', type=Path, action='append', default=[], help='explicit UTF-8 context file; repeatable')
    parser.add_argument('--prepare', action='store_true', help='warm/switch atomically before running')
    parser.add_argument('--allow-unload', action='store_true', help='with --prepare; only if external clients are idle')
    parser.add_argument('--no-think', action='store_true', help='explicitly disable thinking for this call')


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


def main(argv=None):
    try:
        models, roles = load_config()
        parser = argparse.ArgumentParser(description=__doc__)
        subs = parser.add_subparsers(dest='command', required=True)
        subs.add_parser('status', help='inspect installed profiles and residents without mutating Ollama')
        switch = subs.add_parser('switch', help='prepare and verify an explicit profile')
        switch.add_argument('profile', choices=sorted(models))
        switch.add_argument('--allow-unload', action='store_true', help='only if external clients are idle')
        run = subs.add_parser('run', help='run a role against its pinned model')
        run.add_argument('role', choices=sorted(roles))
        run.add_argument('--input', type=Path, required=True, help='UTF-8 task file or - for stdin')
        add_run_options(run)
        dispatch = subs.add_parser('dispatch', help='route a coordinator handoff with explicit operator approval')
        dispatch.add_argument('report', type=Path, help='JSON output from agentctl run coordinator')
        dispatch.add_argument('--approve', choices=sorted(DISPATCH), required=True)
        add_run_options(dispatch)
        recover = subs.add_parser('recover', help='clear interrupted-operation guards; does not unload anything')
        recover.add_argument('--confirm-idle', required=True, action='store_true')
        qa = subs.add_parser('qa', help='run one operator-approved check without asking a model for commands')
        qa.add_argument('check')
        qa.add_argument('--workspace', type=Path, required=True)
        qa.add_argument('--manifest', type=Path, required=True, help='trusted JSON check manifest')
        args = parser.parse_args(argv)
        app = Controller(Ollama(), STATE, models, {k: v['profile'] for k, v in roles.items()})
        rc = 0
        if args.command == 'status':
            result = app.status()
        elif args.command == 'recover':
            result = app.recover()
        elif args.command == 'switch':
            result = app.switch(args.profile, args.allow_unload)
        elif args.command == 'qa':
            result = run_check(args.workspace.resolve(), args.check, json.loads(read_text(args.manifest)))
            rc = result['exit_code']
            rc = min(255, rc if rc >= 0 else 128 - rc)
        else:
            if args.allow_unload and not args.prepare:
                parser.error('--allow-unload requires --prepare')
            if args.command == 'dispatch':
                tag = models[roles['coordinator']['profile']].tag
                role, task = approved_handoff(json.loads(read_text(args.report)), args.approve, tag)
            else:
                role = args.role
                task = (sys.stdin.buffer.read(MAX_INPUT + 1).decode('utf-8')
                        if str(args.input) == '-' else read_text(args.input))
            prompt = read_text(ROOT / 'roles' / roles[role]['prompt'])
            if not task.strip():
                raise Failure('task input is empty')
            for path in args.context:
                task += f'\n\n--- Context file: {path.name} ---\n{read_text(path)}'
                if len(task.encode('utf-8')) > MAX_INPUT:
                    raise Failure('combined task/context exceeds 1 MiB')
            if len(task.encode('utf-8')) > MAX_INPUT:
                raise Failure('task input exceeds 1 MiB')
            result = app.run(role, prompt, task, False if args.no_think else None,
                             args.prepare, args.allow_unload)
            rc = 3 if result['finish_reason'] == 'length' else 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return rc
    except (Failure, OSError, ValueError, TypeError, KeyError) as exc:
        print(f'agentctl: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('agentctl: interrupted; check status before retrying', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
