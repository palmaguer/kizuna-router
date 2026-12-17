#!/usr/bin/env python3
"""Compatibility entry point for operator_workflow."""

import sys

from kizuna_router.workflows.operator import main


if __name__ == '__main__':
    sys.exit(main())
