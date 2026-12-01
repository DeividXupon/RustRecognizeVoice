"""Read bearer credentials shared by multiple provider capabilities."""

import os
import re
from pathlib import Path


def api_key(provider: str, key_file: Path) -> str | None:
    """Read a bounded bearer credential, giving the environment precedence."""
    key = os.environ.get(f"{provider.upper()}_API_KEY")
    if not key:
        try:
            with key_file.open(encoding="utf-8") as source:
                key = source.read(4097)
        except (OSError, UnicodeError):
            return None
    key = key.strip()
    return key if re.fullmatch(r"[!-~]{1,4096}", key) else None
