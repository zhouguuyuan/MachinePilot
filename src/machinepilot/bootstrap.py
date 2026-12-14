"""Independent interpreters reuse the installed tree; Git runtimes need not reinstall the entire package."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from machinepilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
