"""Resolve an optional external SearXNG endpoint from installation settings."""

LEGACY_SEARXNG_URL = "http://127.0.0.1:8080"


def external_searxng_url(value: object) -> str | None:
    """Choose the managed dependency for blank settings or the old loopback default."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid SearXNG base URL")
    return None if not value or value.rstrip("/") == LEGACY_SEARXNG_URL else value
