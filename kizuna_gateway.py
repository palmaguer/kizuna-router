"""Compatibility entry point for kizuna_gateway."""

import sys

from kizuna_router.gateway.server import main


if __name__ == '__main__':
    sys.exit(main())
