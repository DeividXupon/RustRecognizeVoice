"""Synthetic fixtures for route coordinator scenarios."""

from collections import deque
from xupon.conversation.routing.contracts import RouteStep


LIGHT = "home_automation.hardware.lights"


PC = "home_automation.computer.power"


SCHEMA = {
    "type": "object",
    "properties": {"room": {"type": "string"}},
    "required": ["room"],
    "additionalProperties": False,
}


class RecordedRouter:
    def __init__(self):
        self.decisions = deque()
        self.calls = deque()
        self.inputs = []
        self.selections = []

    async def classify(self, text, routes, context=()):
        self.inputs.append((text, tuple(context)))
        result = self.decisions.popleft()
        if isinstance(result, Exception):
            raise result
        return tuple(
            value if isinstance(value, RouteStep) else RouteStep(*value)
            for value in result
        )

    async def select(self, step, tools, context=(), hints=""):
        self.selections.append(
            (step.path, tuple(context), [tool.name for tool in tools])
        )
        return self.calls.popleft()

    async def aclose(self):
        pass
