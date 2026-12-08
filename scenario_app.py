#!/usr/bin/env python3
"""The app: python3 scenario_app.py   -> opens a page in your browser where you upload scenario A,
scenario B and the equations, then see the main differences, ask why results moved, and download
everything (CSV, slides, the full report). Runs on this computer only (127.0.0.1).

The code is in app/ (the page and its server), engine/, compare/ and impact/. Keep the folders next to this file.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.server import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
