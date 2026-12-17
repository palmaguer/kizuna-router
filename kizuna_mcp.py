"""Compatibility entry point for kizuna_mcp."""

import sys

from kizuna_router.integrations.mcp import main


if __name__ == '__main__':
    sys.exit(main())
