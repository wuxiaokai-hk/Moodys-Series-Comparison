#!/usr/bin/env python3
"""Compare two scenarios: python3 scenario_compare.py <command> ...   (-h for the commands)

The code is in engine/ (shared) and compare/ (this tool). Keep the folders next to this file.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from compare.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
