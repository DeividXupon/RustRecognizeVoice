"""Submit a scheduled ntfy message and validate its remote acknowledgement."""

from collections.abc import Mapping
from typing import Protocol

import requests

from xupon.features.reminders.delivery import DeliveryError
from xupon.storage.provider_details import ProviderFailure, read_sync_error_response
from xupon.storage.spans import measure


class DeliveryRequest(Protocol):
    """HTTP operations needed to acknowledge, schedule or cancel an ntfy sequence."""

    def __call__(
        self,
        method: str,
        url: str,
        /,
        *,
        timeout: tuple[int, int],
        allow_redirects: bool,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> requests.Response:
        """Issue one bounded request. The timeout pair is connect and read time in seconds."""
        ...


class NtfyDelivery:
    """Schedule and cancel remote reminder messages by their stable sequence."""

    def __init__(self, request: DeliveryRequest = requests.request) -> None:
        """Accept an HTTP request function so delivery can be tested without a live topic."""
        self.request = request

    @measure("ntfy", "reminders")
    def cancel(self, topic: str, sequence: str) -> None:
        """Cancel the previously scheduled message for this topic and sequence."""
        try:
            response = self.request(
                "DELETE",
                f"https://ntfy.sh/{topic}/{sequence}",
                timeout=(3, 7),
                allow_redirects=False,
            )
            if response.status_code not in (200, 404):
                raise DeliveryError(
                    "Notification cancellation was not acknowledged"
                ) from ProviderFailure(
                    {
                        "reason": "http_error",
                        **read_sync_error_response(response, credentials=(topic,)),
                    }
                )
        except requests.RequestException as error:
            raise DeliveryError("Notification service unavailable") from error

    @measure("ntfy", "reminders")
    def schedule(
        self, topic: str, sequence: str, body: str, title: str, due: int, delayed: bool
    ) -> None:
        """Send a bounded request with the stable sequence and optional future delivery timestamp."""
        headers = {"Title": title, "Content-Type": "text/plain; charset=utf-8"}
        if delayed:
            headers["At"] = str(due)
        try:
            response = self.request(
                "POST",
                f"https://ntfy.sh/{topic}/{sequence}",
                data=body.encode("utf-8"),
                headers=headers,
                timeout=(3, 7),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise DeliveryError(
                    "Notification schedule was not acknowledged"
                ) from ProviderFailure(
                    {
                        "reason": "http_error",
                        **read_sync_error_response(response, credentials=(topic,)),
                    }
                )
            data = response.json()
            if (
                not isinstance(data, dict)
                or data.get("topic") != topic
                or not isinstance(data.get("id"), str)
                or not data["id"]
                or type(data.get("time")) is not int
                or abs(data["time"] - due) > 10
            ):
                raise DeliveryError("Invalid notification acknowledgement")
        except (requests.RequestException, ValueError, TypeError) as error:
            raise DeliveryError("Notification service unavailable") from error
