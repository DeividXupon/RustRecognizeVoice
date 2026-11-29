"""Validate public URLs included as research evidence."""

import ipaddress
from urllib.parse import urlsplit


def public_url(value: object) -> str | None:
    """Accept a public HTTP(S) citation and discard invalid or private destinations."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    value = value.rstrip(".,;:!?)]}")
    try:
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.password
            or any(ord(c) < 32 for c in value)
        ):
            return None
        host = url.hostname.casefold().rstrip(".")
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host or host.replace(".", "").isdigit():
                return None
        return value
    except ValueError:
        return None
