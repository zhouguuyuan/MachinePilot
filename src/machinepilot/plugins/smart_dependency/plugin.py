"""Runs through a platform-controlled worker and also supports standard JSON stdin/stdout."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from machinepilot.worker import main
if __name__ == "__main__":
    raise SystemExit(main(plugin_id="smart-dependency"))
