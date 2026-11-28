"""Delivery contracts for persisted reminders and user-confirmed notification tests."""

from dataclasses import dataclass
from typing import Protocol


class DeliveryError(Exception):
    """A display-safe error while submitting or cancelling a notification."""
    pass


@dataclass(frozen=True)
class ScheduledTest:
    """Provider acknowledgement used to check when a delivery can be confirmed."""
    test_id: str
    scheduled_for: int


class NotificationTestPublisher(Protocol):
    """Submit the onboarding message and return a receipt for its future delivery."""
    async def schedule_test(self, topic: str, body: str, title: str, due: int) -> ScheduledTest:
        """Schedule a test at the absolute due timestamp and return its provider receipt."""
        ...


class ReminderDelivery(Protocol):
    """Schedule and cancel reminders using an idempotent sequence within a topic."""
    def cancel(self, topic: str, sequence: str) -> None:
        """Cancel a previously scheduled message by sequence."""
        ...
    def schedule(self, topic: str, sequence: str, body: str, title: str, due: int, delayed: bool) -> None:
        """Submit a reminder immediately or for an absolute Unix due time."""
        ...
