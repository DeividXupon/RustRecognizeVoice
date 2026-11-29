"""Shared Kilo Gateway endpoint, credentials and status messages."""

import os
import re

from xupon.bootstrap.regional import message
from xupon.storage import configuration

URL = "https://ai-gateway.kilo.ai/api/v1/chat/completions"


def api_key() -> str:
    """Use the process override, a private dashboard key or anonymous access, in that order."""
    key = os.environ.get("KILO_API_KEY")
    if not key:
        try:
            with configuration.KILO_API_KEY_FILE.open(encoding="utf8") as source:
                key = source.read(4097)
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeError):
            raise ValueError(message("kilo.auth")) from None
    key = key.strip()
    if not re.fullmatch(r"[!-~]{1,4096}", key):
        raise ValueError(message("kilo.auth"))
    return key


def http_error_key(status: int) -> str:
    """Translate gateway failures without forwarding provider text or credentials."""
    code = {
        400: "config",
        401: "auth",
        402: "billing",
        403: "auth",
        404: "config",
        429: "quota",
    }.get(status, "unavailable")
    return f"kilo.{code}"
