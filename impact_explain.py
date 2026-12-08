#!/usr/bin/env python3
"""Why did these results move? python3 impact_explain.py serve|report ...   (-h for the options)

The code is in engine/ (shared) and impact/ (this tool). Keep the folders next to this file.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from impact.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
