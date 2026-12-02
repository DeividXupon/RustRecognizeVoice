"""Locate the WASAPI executable on platforms that can run it."""

import os
import sys
from pathlib import Path

HOST_PATH = Path(".runtime/audio-host/xupon-audio-host.exe")


def host_available(root: Path) -> bool:
    """Select the installed host on native Windows or Linux under WSL."""
    host = root / HOST_PATH
    if sys.platform == "win32":
        return host.is_file()
    if sys.platform != "linux" or not (host.is_file() and os.access(host, os.X_OK)):
        return False
    try:
        release = Path("/proc/sys/kernel/osrelease").read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return False
    return "microsoft" in release.lower()
