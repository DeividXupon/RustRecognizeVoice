"""Identify supported research engines, Exa search modes and the SearXNG endpoint."""

ENGINE_LABELS = {
    "ddgs": "DDGS",
    "searxng": "SearXNG",
    "exa": "Exa",
    "openai": "OpenAI",
    "claude": "Claude",
}
DEFAULT_EXA_MODEL = "lite"
EXA_MODELS = {
    "lite": "Lite",
    "auto": "Auto",
    "deep-lite": "Deep Lite",
    "deep": "Deep",
    "instant": "Instant",
    "fast": "Fast",
    "deep-reasoning": "Deep Reasoning",
}
LEGACY_SEARXNG_URL = "http://127.0.0.1:8080"


def external_searxng_url(value: object) -> str | None:
    """Choose the managed dependency for blank settings or the old loopback default."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid SearXNG base URL")
    return None if not value or value.rstrip("/") == LEGACY_SEARXNG_URL else value
