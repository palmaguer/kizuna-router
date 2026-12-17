"""Shared entry point for legacy launcher paths in this checkout."""

from pathlib import Path
from runpy import run_module
import sys


def launch(module):
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
    run_module(module, run_name='__main__', alter_sys=True)
