"""Bounded reads for local input files and packaged role prompts."""

from importlib.resources import files

from kizuna.runtime.backend import Failure

MAX_INPUT = 1024 * 1024


def read_text(path):
    with path.open('rb') as file:
        raw = file.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise Failure(f'file exceeds 1 MiB: {path}')
    return raw.decode('utf-8')


def read_role_prompt(role):
    return read_text(files('kizuna.roles').joinpath(f'{role}.md'))
