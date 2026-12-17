"""Compatibility entry point for kizuna_cli."""

import sys

from kizuna_router.cli.main import main


if __name__ == '__main__':
    sys.exit(main())
