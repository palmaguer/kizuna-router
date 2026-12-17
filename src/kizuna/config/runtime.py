"""Convert canonical settings into Controller inputs without contacting a runtime.

load_runtime_config(path) returns (loopback_origin, models, role_to_profile).
Only loopback HTTP origins are currently usable by the gateway and controller.
"""
import os
from pathlib import Path

from kizuna.files import read_text
from kizuna.backends import BACKENDS
from kizuna.runtime.backend import Model
from kizuna.http import normalize_origin, unique_json

ROLES = frozenset(('coordinator', 'architect', 'developer', 'qa', 'docs'))
ROLE_ORDER = ('coordinator', 'architect', 'developer', 'qa', 'docs')


def parse_runtime_config(raw):
    data = unique_json(raw)
    if not isinstance(data, dict) or set(data) not in ({'providers', 'roles'}, {'providers', 'roles', 'connection'}):
        raise ValueError('invalid configuration fields')
    providers, roles = data['providers'], data['roles']
    if not isinstance(providers, dict) or not providers or not isinstance(roles, dict) or set(roles) != ROLES:
        raise ValueError('configuration must contain providers and exactly the five roles')
    models, endpoints, kinds = {}, set(), set()
    for name, entry in providers.items():
        if not isinstance(name, str) or not name or name != name.strip() or not isinstance(entry, dict):
            raise ValueError('invalid profile')
        kind = entry.get('type')
        if not isinstance(kind, str) or kind not in BACKENDS:
            raise ValueError('only Ollama and LM Studio are supported as managed runtimes')
        kinds.add(kind)
        if set(entry) - {'type', 'endpoint', 'model', 'weight', 'context', 'verified', 'listed', 'remote_opt_in'}:
            raise ValueError('unknown provider field')
        for flag in ('verified', 'listed', 'remote_opt_in'):
            if flag in entry and type(entry[flag]) is not bool:
                raise ValueError('invalid provider flag')
        endpoints.add(normalize_origin(entry.get('endpoint')))
        tag, lane, context = entry.get('model'), entry.get('weight'), entry.get('context')
        if (not valid_model_tag(tag) or lane not in ('light', 'heavy')
                or type(context) is not int or context <= 0):
            raise ValueError('invalid model, lane or explicit context')
        models[name] = Model(tag, context, lane)
    if len(endpoints) != 1 or len(kinds) != 1 or len({m.tag for m in models.values()}) != len(models):
        raise ValueError('models must have unique tags and share one backend and endpoint')
    if sum(m.lane == 'light' for m in models.values()) != 1:
        raise ValueError('exactly one light model is required')
    if any(not isinstance(profile, str) or profile not in models for profile in roles.values()):
        raise ValueError('role references an unknown profile')
    if models[roles['coordinator']].lane != 'light':
        raise ValueError('coordinator must use the light model')
    if 'connection' in data:
        connection = data['connection']
        if (not isinstance(connection, dict) or set(connection) != {'name', 'fallback'}
                or not isinstance(connection['name'], str) or not connection['name'].strip()
                or not isinstance(connection['fallback'], str) or connection['fallback'] not in models):
            raise ValueError('invalid connection name or fallback profile')
    return data, (next(iter(endpoints)), models, dict(roles))


def default_runtime_path():
    config_home = Path(os.environ.get('XDG_CONFIG_HOME', ''))
    if not config_home.is_absolute():
        config_home = Path.home() / '.config'
    return config_home / 'kizuna' / 'runtime.json'


def load_runtime_settings(path=None):
    config_path = default_runtime_path() if path is None else Path(path)
    try:
        return parse_runtime_config(read_text(config_path))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f'{config_path} was not found. Run kizuna connect --interactive '
                                'to create the default configuration.') from exc


def load_runtime_config(path=None):
    return load_runtime_settings(path)[1]


def valid_model_tag(tag):
    return (isinstance(tag, str) and bool(tag) and tag == tag.strip()
            and all(c.isprintable() and not c.isspace() for c in tag)
            and not tag.lower().endswith(('-cloud', ':cloud'))
            and not tag.lower().split(':', 1)[0].endswith('-cloud'))
