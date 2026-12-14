#!/usr/bin/env python3
"""Load the pinned Baton version explicitly from a controlled directory without adding the download root to sys.path."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor" / "baton"


def load_baton():
    if "baton" in sys.modules:
        return sys.modules["baton"]
    package = VENDOR / "baton"
    spec = importlib.util.spec_from_file_location(
        "baton", package / "__init__.py", submodule_search_locations=[str(package)]
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Pinned Baton version is missing; check vendor/baton")
    module = importlib.util.module_from_spec(spec)
    sys.modules["baton"] = module
    spec.loader.exec_module(module)
    return module


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    load_baton()
    if argv[:1] == ["--pytest"]:
        files = argv[1:]
        if not 1 <= len(files) <= 3 or any(not Path(p).is_file() for p in files):
            raise SystemExit("Each batch must specify 1 to 3 actual test files")
        os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        import pytest
        return pytest.main(["-c", "/dev/null", "--rootdir", str(ROOT), "-o", "addopts=", "--import-mode=importlib", "-q", *files])
    if argv[:1] == ["--module"]:
        if len(argv) < 2 or not argv[1].startswith("baton."):
            raise SystemExit("--module can execute only explicit baton submodules")
        sys.argv = [argv[1], *argv[2:]]
        runpy.run_module(argv[1], run_name="__main__")
        return 0
    from baton.bootstrap import main as upstream_main
    return upstream_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
