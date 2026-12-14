#!/usr/bin/python3 -I
"""Trusted T-C project entry point supporting python -I without depending on the current working directory."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
from tc.cli import main
if __name__ == '__main__':
    raise SystemExit(main())
