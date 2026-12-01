"""Authenticate first-party OpenAI requests with one installation credential."""

from xupon.adapters.auth._bearer.credentials import api_key
from xupon.bootstrap.regional import message
from xupon.storage import configuration
from xupon.storage.provider_details import ProviderFailure

API = "https://api.openai.com/v1"


def headers(error: type[Exception]) -> dict[str, str]:
    """Resolve the active key only when a selected adapter makes a request."""
    key = api_key("openai", configuration.OPENAI_API_KEY_FILE)
    if not key:
        raise error(message("openai.auth")) from ProviderFailure(
            {"reason": "missing_key"}
        )
    return {"Authorization": f"Bearer {key}"}
