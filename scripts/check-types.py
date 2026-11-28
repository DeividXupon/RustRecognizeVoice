#!/usr/bin/env python3
"""Run strict mypy on the worker, maintenance scripts and package diagnostics."""

import subprocess
import sys
from pathlib import Path


def main() -> int:
    """Use the active environment's SDKs and return mypy's exit status to CI."""
    root = Path(__file__).resolve().parents[1]
    return subprocess.run([sys.executable, "-m", "mypy"], cwd=root).returncode


if __name__ == "__main__":
    raise SystemExit(main())
