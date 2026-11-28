"""Exercise ordered execution with synthetic requests and observable device calls."""

import asyncio
from contextlib import aclosing
from xupon.conversation.routing.contracts import Clarification, ToolSpec
from xupon.conversation.routing.coordinator import LocalTool, spoken
from xupon.conversation.tools import ToolCall, ToolServices
from tests.support.router import LIGHT, PC
from tests.support.route_coordinator import (
    RouteCoordinatorFixture,
)


class RouteCoordinatorTests(RouteCoordinatorFixture):
    async def test_unbound_confirmation_cannot_trigger_mutation_even_if_router_guesses_one(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When an unbound confirmation is classified as a mutation,
        Then a guessed action cannot execute.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.choose("ligue a luz", LIGHT, ToolCall("light", {"room": "sala"}))
        await self.run_turn("ligue a luz", 1)
        self.choose("sim", LIGHT, ToolCall("light", {"room": "sala"}))
        await self.run_turn("sim", 2)
        self.assertEqual(self.effects, [("light", {"room": "sala"})])
        self.assertEqual(len(self.router.selections), 1)

    async def test_timeout_from_real_game_contract_reports_uncertainty_and_rejects_retry(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a game launch times out after dispatch,
        Then the outcome is uncertain and the device is not retried.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """

        class Game:
            count = 0

            async def execute(self, game, **opts):
                self.count += 1
                raise TimeoutError()

        game = Game()
        self.choose(
            "play Majora",
            "home_automation.computer.games",
            ToolCall("play_tv", {"jogo": "majora", "destino": "pc"}),
        )

        async def attempt():
            return [
                p
                async for p in self.app.stream(
                    "play Majora",
                    writer=self.write,
                    services=ToolServices(play_tv=game),
                    conversation_id="a",
                    turn_id=3,
                )
            ]

        self.assertTrue(
            any(
                isinstance(p, dict) and p.get("phase") == "error"
                for p in await attempt()
            )
        )
        self.assertEqual(await attempt(), [spoken("uncertain")])
        self.assertEqual(game.count, 1)
        self.assertEqual(self.writes, [])

    async def test_superseded_after_searching_event_cannot_send_a_game_command(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a game request is superseded after reporting searching,
        Then no stale game command is sent.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """

        class Game:
            count = 0

            async def execute(self, game, **opts):
                self.count += 1
                return {"status": "started"}

        game = Game()
        self.choose(
            "play Majora",
            "home_automation.computer.games",
            ToolCall("play_tv", {"jogo": "majora", "destino": "pc"}),
        )
        stream = self.app.stream(
            "play Majora",
            writer=self.write,
            services=ToolServices(play_tv=game),
            conversation_id="a",
            turn_id=1,
        )
        async with aclosing(stream):
            self.assertEqual((await anext(stream))["phase"], "searching")
            self.choose("hello", "conversation.answer")
            await self.run_turn("hello", 2)
            with self.assertRaises(asyncio.CancelledError):
                await anext(stream)
        self.assertEqual(game.count, 0)

    async def test_stale_writer_stream_cannot_emit_more_text(self) -> None:
        """Given an isolated router with observable device calls,
        When a superseded writer yields a late fragment,
        Then the fragment cannot reach the active response.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """

        async def long_answer(text, evidence):
            yield "first"
            yield "late"

        self.choose("hello", "conversation.answer")
        async with aclosing(self.stream("hello", 1, writer=long_answer)) as stream:
            self.assertEqual(await anext(stream), "first")
            self.choose("good morning", "conversation.answer")
            await self.run_turn("good morning", 2)
            with self.assertRaises(asyncio.CancelledError):
                await anext(stream)

    async def test_bare_yes_no_cannot_answer_a_missing_location_or_switch_branches(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When yes or no is offered for a missing location,
        Then the reply cannot fill that location or switch branches.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.choose("start the computer", PC, Clarification("Which room?", "power"))
        await self.run_turn("start the computer", 1)
        for i, path in enumerate((PC, LIGHT, "needs_context")):
            self.choose("no", path)
            await self.run_turn("no", 2 + i)
        self.assertEqual(self.effects, [])
        self.assertEqual(len(self.router.selections), 1)

    async def test_boolean_completion_uses_the_pending_device_and_fills_exactly_one_slot(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a pending device operation needs one boolean,
        Then the answer fills only that slot on the original device.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """

        async def switch(args):
            self.effects.append(dict(args))
            return {"status": "done"}

        schema = {
            "type": "object",
            "properties": {"room": {"type": "string"}, "state": {"type": "boolean"}},
            "required": ["room", "state"],
            "additionalProperties": False,
        }
        self.app.extensions[LIGHT] = LocalTool(
            ToolSpec("light", "switch light", schema), switch
        )
        self.choose(
            "change the kitchen light",
            LIGHT,
            Clarification("Should it be on?", "light", {"room": "kitchen"}),
        )
        await self.run_turn("change the kitchen light", 1)
        self.choose("no", "needs_context")
        await self.run_turn("no", 2)
        self.assertEqual(self.effects, [{"room": "kitchen", "state": False}])
        self.assertEqual(len(self.router.selections), 1)

    async def test_pending_tail_is_bound_to_the_original_recognized_speaker(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When another speaker tries to resume pending actions,
        Then the original speaker's tail remains private.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.router.decisions.append(
            [(PC, "start the computer"), (LIGHT, "switch on the light")]
        )
        self.router.calls.append(Clarification("Which computer?", "power"))
        await self.run_turn(
            "start the computer and switch on the light",
            1,
            speaker={"phase": "known", "speaker_id": "alice"},
        )
        self.choose("in the office", "needs_context")
        await self.run_turn(
            "in the office", 2, speaker={"phase": "known", "speaker_id": "bob"}
        )
        self.assertEqual(self.router.inputs[-1], ("in the office", ()))
        self.assertEqual(self.effects, [])

    async def test_after_a_reset_in_a_compound_no_tool_sees_the_previous_session(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a compound request resets context,
        Then subsequent tools cannot see the previous session.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.choose("turn on the light", LIGHT, ToolCall("light", {"room": "study"}))
        await self.run_turn("turn on the light", 1)
        self.choose("start over and power up", "needs_context")
        self.router.decisions.append(
            [("conversation.reset", "start over"), (PC, "power up")]
        )
        self.router.calls.append(Clarification("Which computer?", "power"))
        await self.run_turn("start over and power up", "a:stable")
        self.assertEqual(self.router.selections[-1][1], ())
        current = self.app.state.session
        count = len(self.router.inputs)
        await self.run_turn(
            "start over and power up", current + ":stable", session=current
        )
        self.assertEqual(len(self.router.inputs), count)
