"""Shared setup for the route coordinator scenarios."""

from unittest import IsolatedAsyncioTestCase
from xupon.conversation.routing.contracts import ToolSpec
from xupon.conversation.routing.coordinator import LocalTool, RouteCoordinator
from xupon.conversation.tools import ToolServices
from tests.support.router import LIGHT, PC, SCHEMA, RecordedRouter


class RouteCoordinatorFixture(IsolatedAsyncioTestCase):
    def setUp(self):
        self.router = RecordedRouter()
        self.effects, self.writes = [], []

        def handler(name):
            async def act(args):
                self.effects.append((name, dict(args)))
                return {"status": "on"}

            return LocalTool(ToolSpec(name, name, SCHEMA), act)

        self.app = RouteCoordinator(
            self.router, extensions={LIGHT: handler("light"), PC: handler("power")}
        )

    async def write(self, text, result):
        self.writes.append((text, result))
        yield "reply"

    def stream(self, text, id, **opts):
        return self.app.stream(
            text,
            turn_id=id,
            conversation_id=opts.pop("session", "a"),
            services=ToolServices(),
            writer=opts.pop("writer", self.write),
            **opts,
        )

    async def run_turn(self, text, id, **opts):
        return [item async for item in self.stream(text, id, **opts)]

    def choose(self, text, path, call=None):
        self.router.decisions.append([(path, text)])
        if call:
            self.router.calls.append(call)
