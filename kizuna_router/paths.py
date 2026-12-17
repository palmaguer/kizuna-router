"""Checkout-relative paths and bounded reads for local input files."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_INPUT = 1024 * 1024


def read_text(path):
    with path.open('rb') as file:
        raw = file.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise Failure(f'file exceeds 1 MiB: {path}')
    return raw.decode('utf-8')
