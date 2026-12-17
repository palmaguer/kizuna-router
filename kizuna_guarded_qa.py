"""Compatibility entry point for kizuna_guarded_qa."""

import sys

from kizuna_router.workflows.guarded_qa import main


if __name__ == '__main__':
    sys.exit(main())
