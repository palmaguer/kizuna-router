"""Compatibility entry point for agentctl."""

import sys

from kizuna_router.cli.agentctl import main


if __name__ == '__main__':
    sys.exit(main())
