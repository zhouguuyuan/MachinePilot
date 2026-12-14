#!/usr/bin/env python3
"""Unified source-tree entry point; launch with -I."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from machinepilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
