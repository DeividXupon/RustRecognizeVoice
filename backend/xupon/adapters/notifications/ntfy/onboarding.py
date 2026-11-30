"""Submit one notification test and verify that ntfy scheduled it for the requested topic."""

import re

import httpx

from xupon.features.reminders.delivery import DeliveryError, ScheduledTest
from xupon.storage.provider_details import ProviderFailure, payload_details
from xupon.storage.spans import measure


class NtfyTestPublisher:
    """Submit the scheduled onboarding test and retain its server acknowledgement."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Accept a transport for deterministic delivery and failure tests."""
        self.transport = transport

    @measure("ntfy", "notification_test")
    async def schedule_test(
        self, topic: str, body: str, title: str, due: int
    ) -> ScheduledTest:
        """Return the acknowledged test ID and delivery time or a display-safe failure."""
        try:
            async with httpx.AsyncClient(
                transport=self.transport,
                timeout=httpx.Timeout(10, connect=5),
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    f"https://ntfy.sh/{topic}",
                    content=body.encode("utf-8"),
                    headers={
                        "Title": title,
                        "At": str(due),
                        "Content-Type": "text/plain; charset=utf-8",
                    },
                )
                if response.status_code != 200:
                    raise DeliveryError(
                        "Notification test was not acknowledged"
                    ) from ProviderFailure(
                        {
                            "reason": "http_error",
                            "http_status": response.status_code,
                            **payload_details(response.content, credentials=(topic,)),
                        }
                    )
                data = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as error:
            raise DeliveryError("Notification test receipt unavailable") from error
        if not isinstance(data, dict) or data.get("topic") != topic:
            raise DeliveryError("Invalid notification test topic")
        test_id, scheduled_for = data.get("id"), data.get("time")
        if (
            not isinstance(test_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", test_id)
            or type(scheduled_for) is not int
            or abs(scheduled_for - due) > 5
        ):
            raise DeliveryError("Invalid notification test receipt")
        return ScheduledTest(test_id, scheduled_for)
