"""Construct selected adapters on demand and retain successful clients for worker reuse."""

from collections.abc import Callable, Mapping
from threading import Lock
from typing import Generic, TypeVar

from xupon.storage.spans import provider_attempt

T = TypeVar("T")


class ProviderChain(Generic[T]):
    """Keep factory failures local to their attempt and retry construction next request."""

    def __init__(
        self, factories: Mapping[str, Callable[[], T]], capability: str
    ) -> None:
        """Retain startup order without opening transports or loading local models."""
        if not factories:
            raise ValueError("An adapter chain requires a primary provider")
        self.names = tuple(factories)
        self.last = self.names[-1]
        self.factories = factories
        self.capability = capability
        self.instances: dict[str, T] = {}
        self.lock = Lock()

    def get(self, name: str) -> T:
        """Share successfully constructed adapters across requests."""
        with self.lock:
            if name not in self.instances:
                with provider_attempt(name, self.capability, operation="initialize"):
                    self.instances[name] = self.factories[name]()
            return self.instances[name]
