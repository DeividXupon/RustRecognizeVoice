"""Pool Vertex requests for the lifetime of a streaming or batch router."""

import asyncio
import re
from typing import Protocol

import httpx

from xupon.adapters.auth.google.credentials import CloudAuthError
from xupon.bootstrap.regional import message
from xupon.conversation.routing.contracts import RouterUnavailable, RoutingError
from xupon.storage.provider_details import ProviderFailure, response_body


class TokenSource(Protocol):
    """Supply credentials to the intent client independently of the text writer."""

    async def token(self) -> str:
        """Return a usable bearer token asynchronously."""
        ...


class VertexClient:
    """Run bounded non-streaming Vertex calls for classification and tool selection."""

    def __init__(
        self,
        project: str,
        model: str,
        auth: TokenSource,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Bind project, model, credentials and optional transport for the router alone."""
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", model):
            raise ValueError("Invalid Gemini router model ID")
        self.url = (
            f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/"
            f"publishers/google/models/{model}:generateContent"
        )
        self.model = model
        self.project = project
        self.auth = auth
        self.transport = transport
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    def _http(self) -> httpx.AsyncClient:
        """Lazily open the shared HTTP connection pool."""
        if self._closed:
            raise RoutingError("Intent router is closed")
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20, transport=self.transport)
        return self._client

    async def aclose(self) -> None:
        """Close the connection pool when the routing session shuts down."""
        self._closed = True
        if self._client is not None:
            await self._client.aclose()

    async def parts(
        self,
        payload: dict[str, object],
        usage: dict[str, int] | None = None,
    ) -> list[dict[str, object]]:
        """Return validated parts and optionally collect token counts for this request."""
        try:
            async with asyncio.timeout(25):
                http = self._http()
                token = await self.auth.token()
                response = await http.post(
                    self.url,
                    json=payload,
                    headers={
                        "Authorization": "Bearer " + token,
                        "X-Goog-User-Project": self.project,
                    },
                )
                if response.status_code != 200:
                    key = {
                        400: "gemini.config",
                        401: "gemini.auth_expired",
                        403: "gemini.permission",
                        404: "gemini.unknown_model",
                        429: "gemini.quota",
                    }.get(response.status_code, "gemini.unavailable")
                    details = response_body(response, response.content)
                    details["reason"] = key
                    raise RouterUnavailable(
                        message(key, spoken=True, model=self.model)
                    ) from ProviderFailure(details)
                data: object = response.json()
        except CloudAuthError:
            raise RouterUnavailable(message("gemini.login", spoken=True)) from None
        except (httpx.TimeoutException, TimeoutError):
            raise RouterUnavailable(message("gemini.timeout", spoken=True)) from None
        except httpx.HTTPError:
            raise RouterUnavailable(message("gemini.connection", spoken=True)) from None
        except ValueError:
            raise RoutingError("Invalid routing service response") from None
        if not isinstance(data, dict):
            raise RoutingError("Invalid routing service response")
        if data.get("error"):
            details = response_body(response, response.content)
            details["reason"] = "gemini.unavailable"
            raise RoutingError("Invalid routing service response") from ProviderFailure(
                details
            )
        if usage is not None and isinstance(counts := data.get("usageMetadata"), dict):
            usage.update(
                {
                    key: count
                    for key in (
                        "promptTokenCount",
                        "candidatesTokenCount",
                        "totalTokenCount",
                        "cachedContentTokenCount",
                        "thoughtsTokenCount",
                        "toolUsePromptTokenCount",
                    )
                    if type(count := counts.get(key)) is int and count >= 0
                }
            )
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or len(candidates) != 1
            or not isinstance(candidates[0], dict)
        ):
            raise RoutingError("Expected one complete routing candidate")
        candidate = candidates[0]
        content = candidate.get("content")
        if candidate.get("finishReason") != "STOP" or not isinstance(content, dict):
            raise RoutingError("Incomplete routing candidate")
        parts = content.get("parts")
        if not isinstance(parts, list) or not all(
            isinstance(part, dict) for part in parts
        ):
            raise RoutingError("Invalid routing candidate content")
        return [part for part in parts if not part.get("thought")]
