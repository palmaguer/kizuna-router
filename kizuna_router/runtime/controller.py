"""Role routing and model residency policy."""

import contextlib
import fcntl
import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

STATE = Path.home() / '.local' / 'state' / 'yama-agents'
LANES = ('heavy', 'light')  # Switches always acquire both in this order.
KEEP_ALIVE = '30m'


class Failure(Exception):
    pass


@dataclass(frozen=True)
class Model:
    tag: str
    context: int
    lane: str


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
                                 (not loading or loaded[model.tag][1] == model.context) and
                                 (self.light.tag not in loaded or
                                  loaded[self.light.tag][1] == self.light.context), error)

    def switch_locked(self, profile, allow_unload, *, allow_missing_light=False):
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
        if light_mismatch and target.lane == 'heavy':
            raise Failure(f'{self.light.tag}: resident context differs; prepare the coordinator '
                          'profile separately before switching the heavy model')
        if (light_mismatch or target_mismatch) and not allow_unload:
            model = self.light if light_mismatch else target
            raise Failure(f'{model.tag}: resident context differs; use --allow-unload only '
                          'after confirming that no external client is using it')
        actions = []
        if light_mismatch:
            loaded = self.change(self.light, installed, loaded.keys() - {self.light.tag})
            actions.append({'stop': self.light.tag})
        if target.lane == 'heavy' and heavy and (heavy != target.tag or target_mismatch):
            if not allow_unload:
                raise Failure(f'{heavy} is resident; use --allow-unload after confirming '
                              'that no external client is using it')
            loaded = self.change(self.by_tag[heavy], installed, loaded.keys() - {heavy})
            actions.append({'stop': heavy})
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
