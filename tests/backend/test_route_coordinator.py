"""Exercise ordered execution with synthetic requests and observable device calls."""

import asyncio
from collections import deque
from contextlib import aclosing
from unittest import IsolatedAsyncioTestCase

from xupon.conversation.routing.contracts import Clarification, RouteStep, ToolSpec
from xupon.conversation.routing.coordinator import LocalTool, RouteCoordinator, spoken
from xupon.conversation.tools import ToolCall, ToolServices


LIGHT = "home_automation.hardware.lights"
PC = "home_automation.computer.power"
SCHEMA = {"type": "object", "properties": {"room": {"type": "string"}}, "required": ["room"],
          "additionalProperties": False}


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
        return tuple(value if isinstance(value, RouteStep) else RouteStep(*value) for value in result)

    async def select(self, step, tools, context=(), hints=""):
        self.selections.append((step.path, tuple(context), [tool.name for tool in tools]))
        return self.calls.popleft()

    async def aclose(self):
        pass


class RouteCoordinatorTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.router = RecordedRouter()
        self.effects, self.writes = [], []

        def handler(name):
            async def act(args):
                self.effects.append((name, dict(args)))
                return {"status": "on"}
            return LocalTool(ToolSpec(name, name, SCHEMA), act)

        self.app = RouteCoordinator(self.router, extensions={LIGHT: handler("light"), PC: handler("power")})

    async def write(self, text, result):
        self.writes.append((text, result))
        yield "reply"

    def stream(self, text, id, **opts):
        return self.app.stream(text, turn_id=id, conversation_id=opts.pop("session", "a"),
                               services=ToolServices(), writer=opts.pop("writer", self.write), **opts)

    async def run_turn(self, text, id, **opts):
        return [item async for item in self.stream(text, id, **opts)]

    def choose(self, text, path, call=None):
        self.router.decisions.append([(path, text)])
        if call:
            self.router.calls.append(call)

    async def test_irrelevant_history_never_activates_again_in_either_language(self):
        for lang, activate, hello in (("en", "turn on the living room light", "how are you?"),
                                      ("pt", "acenda a luz da sala", "você está bem?")):
            self.choose(activate, LIGHT, ToolCall("light", {"room": "living room"}))
            await self.run_turn(activate, 1, session=lang)
            self.choose(hello, "conversation.answer")
            self.assertEqual(await self.run_turn(hello, 2, session=lang), ["reply"])
            self.assertEqual(self.router.inputs[-1], (hello, ()))
            self.assertEqual(self.writes[-1], (hello, None))
        self.assertEqual(self.effects, [("light", {"room": "living room"})] * 2)
        self.assertEqual([i[2] for i in self.router.selections], [["light"], ["light"]])

    async def test_same_session_followup_reads_at_most_two_records_only_on_demand(self):
        for i, room in enumerate(("kitchen", "living room", "hall")):
            text = "switch on " + room
            self.choose(text, LIGHT, ToolCall("light", {"room": room}))
            await self.run_turn(text, i)
        text = "e a do quarto?"
        self.choose(text, "needs_context")
        self.choose(text, LIGHT, ToolCall("light", {"room": "quarto"}))
        await self.run_turn(text, 4)
        self.assertEqual(self.router.inputs[-2], (text, ()))
        records = self.router.inputs[-1][1]
        self.assertEqual([r["entities"] for r in records], [{"room": "living room"}, {"room": "hall"}])
        self.assertEqual(self.effects[-1], ("light", {"room": "quarto"}))
        self.choose("sim", "needs_context")
        await self.run_turn("sim", 1, session="other")
        self.assertEqual(len(self.effects), 4)

    async def test_execute_two_requests_then_resume_only_missing_step_and_tail(self):
        self.router.decisions.append([(LIGHT, "turn on the light"), (PC, "turn on my computer"),
                                      (LIGHT, "turn on the bedroom light")])
        self.router.calls.extend([ToolCall("light", {"room": "living"}),
                                  Clarification("Which computer?", "power", {})])
        parts = await self.run_turn("turn on the light and turn on my computer and turn on the bedroom light", 1)
        self.assertEqual(parts[-1], "Which computer?")
        self.assertEqual(self.effects, [("light", {"room": "living"})])
        self.choose("study", "needs_context")
        self.router.decisions.append([RouteStep(PC, "study", resumes_pending=True)])
        self.router.calls.append(ToolCall("power", {"room": "study"}))
        self.router.calls.append(ToolCall("light", {"room": "bedroom"}))
        await self.run_turn("study", 2)
        self.assertEqual(self.effects, [("light", {"room": "living"}), ("power", {"room": "study"}),
                                       ("light", {"room": "bedroom"})])
        self.assertEqual(self.router.inputs[-1][1][-1]["outcome"], "pending")

    async def test_clarify_unavailable_and_bad_calls_fail_before_any_external_effect(self):
        self.assertTrue(await self.run_turn("uhm", 1, clarify=True))
        self.assertFalse(self.router.inputs)
        self.choose("unlock my car", "unavailable")
        self.assertTrue(await self.run_turn("unlock my car", 2))
        for i, call in enumerate((ToolCall("power", {"room": "x"}), ToolCall("light", {"target": "x"}))):
            self.router.decisions.append([(PC, "power on"), (LIGHT, "light on")])
            self.router.calls.extend([ToolCall("power", {"room": "x"}), call])
            self.assertTrue(await self.run_turn("power on and light on", 3 + i))
        self.router.decisions.append(TimeoutError())
        self.assertTrue(await self.run_turn("another request", 10))
        self.assertEqual(self.effects, [])
        self.assertEqual(self.writes, [])

    async def test_duplicate_after_failed_writer_or_cancel_does_not_call_device_again(self):
        async def broken_writer(text, evidence):
            raise RuntimeError("writer failed after dispatch")
            yield
        self.choose("ligue a luz", LIGHT, ToolCall("light", {"room": "sala"}))
        with self.assertRaises(RuntimeError):
            await self.run_turn("ligue a luz", 1, writer=broken_writer)
        await self.run_turn("ligue a luz", 1)
        self.router.decisions.append([(LIGHT, "light"), (PC, "computer")])
        self.router.calls.extend([ToolCall("light", {"room": "kitchen"}), ToolCall("power", {"room": "office"})])
        async with aclosing(self.stream("light and computer", 2)) as stream:
            self.assertEqual(await anext(stream), "reply")
        await self.run_turn("light and computer", 2)
        self.assertEqual([name for name, _ in self.effects], ["light", "light"])

    async def test_superseding_a_turn_while_selecting_drops_every_old_action(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_select(*args):
            entered.set()
            await release.wait()
            return ToolCall("light", {"room": "living"})
        self.router.select = slow_select
        self.choose("light on", LIGHT)
        task = asyncio.create_task(self.run_turn("light on", 1))
        await asyncio.wait_for(entered.wait(), 1)
        self.choose("Hi", "conversation.answer")
        await self.run_turn("Hi", 2)
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.effects, [])

    async def test_reset_clears_references_and_rejects_delayed_duplicate_old_session(self):
        self.choose("light on", LIGHT, ToolCall("light", {"room": "living"}))
        await self.run_turn("light on", 1)
        self.choose("start a new conversation", "conversation.reset")
        parts = await self.run_turn("start a new conversation", 2)
        new_id = next(p["session_id"] for p in parts if isinstance(p, dict) and p["event"] == "routed_reset")
        await self.run_turn("light on", 1)
        self.choose("again", "needs_context")
        await self.run_turn("again", 3, session=new_id)
        self.assertEqual(self.effects, [("light", {"room": "living"})])
        self.assertEqual(self.router.inputs[-1], ("again", ()))

    async def test_new_request_in_the_same_branch_drops_old_unstarted_tail(self):
        self.router.decisions.append([(PC, "power up"), (LIGHT, "turn on the light")])
        self.router.calls.append(Clarification("Which room?", "power"))
        await self.run_turn("power up and turn on the light", 1)
        self.choose("power up the office computer", PC, ToolCall("power", {"room": "office"}))
        await self.run_turn("power up the office computer", 2)
        self.assertEqual(self.effects, [("power", {"room": "office"})])

    async def test_unbound_confirmation_cannot_trigger_mutation_even_if_router_guesses_one(self):
        self.choose("ligue a luz", LIGHT, ToolCall("light", {"room": "sala"}))
        await self.run_turn("ligue a luz", 1)
        self.choose("sim", LIGHT, ToolCall("light", {"room": "sala"}))
        await self.run_turn("sim", 2)
        self.assertEqual(self.effects, [("light", {"room": "sala"})])
        self.assertEqual(len(self.router.selections), 1)

    async def test_timeout_from_real_game_contract_reports_uncertainty_and_rejects_retry(self):
        class Game:
            count = 0
            async def execute(self, game, **opts):
                self.count += 1
                raise TimeoutError()
        game = Game()
        self.choose("play Majora", "home_automation.computer.games",
                    ToolCall("play_tv", {"jogo": "majora", "destino": "pc"}))
        async def attempt():
            return [p async for p in self.app.stream("play Majora", writer=self.write, services=ToolServices(play_tv=game),
                                                     conversation_id="a", turn_id=3)]
        self.assertTrue(any(isinstance(p, dict) and p.get("phase") == "error" for p in await attempt()))
        self.assertEqual(await attempt(), [spoken("uncertain")])
        self.assertEqual(game.count, 1)
        self.assertEqual(self.writes, [])

    async def test_superseded_after_searching_event_cannot_send_a_game_command(self):
        class Game:
            count = 0
            async def execute(self, game, **opts):
                self.count += 1
                return {"status": "started"}
        game = Game()
        self.choose("play Majora", "home_automation.computer.games",
                    ToolCall("play_tv", {"jogo": "majora", "destino": "pc"}))
        stream = self.app.stream("play Majora", writer=self.write, services=ToolServices(play_tv=game),
                                 conversation_id="a", turn_id=1)
        async with aclosing(stream):
            self.assertEqual((await anext(stream))["phase"], "searching")
            self.choose("hello", "conversation.answer")
            await self.run_turn("hello", 2)
            with self.assertRaises(asyncio.CancelledError):
                await anext(stream)
        self.assertEqual(game.count, 0)

    async def test_stale_writer_stream_cannot_emit_more_text(self):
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

    async def test_bare_yes_no_cannot_answer_a_missing_location_or_switch_branches(self):
        self.choose("start the computer", PC, Clarification("Which room?", "power"))
        await self.run_turn("start the computer", 1)
        for i, path in enumerate((PC, LIGHT, "needs_context")):
            self.choose("no", path)
            await self.run_turn("no", 2 + i)
        self.assertEqual(self.effects, [])
        self.assertEqual(len(self.router.selections), 1)

    async def test_boolean_completion_uses_the_pending_device_and_fills_exactly_one_slot(self):
        async def switch(args):
            self.effects.append(dict(args))
            return {"status": "done"}
        schema = {"type": "object", "properties": {"room": {"type": "string"}, "state": {"type": "boolean"}},
                  "required": ["room", "state"], "additionalProperties": False}
        self.app.extensions[LIGHT] = LocalTool(ToolSpec("light", "switch light", schema), switch)
        self.choose("change the kitchen light", LIGHT, Clarification("Should it be on?", "light", {"room": "kitchen"}))
        await self.run_turn("change the kitchen light", 1)
        self.choose("no", "needs_context")
        await self.run_turn("no", 2)
        self.assertEqual(self.effects, [{"room": "kitchen", "state": False}])
        self.assertEqual(len(self.router.selections), 1)

    async def test_pending_tail_is_bound_to_the_original_recognized_speaker(self):
        self.router.decisions.append([(PC, "start the computer"), (LIGHT, "switch on the light")])
        self.router.calls.append(Clarification("Which computer?", "power"))
        await self.run_turn("start the computer and switch on the light", 1,
                            speaker={"phase": "known", "speaker_id": "alice"})
        self.choose("in the office", "needs_context")
        await self.run_turn("in the office", 2, speaker={"phase": "known", "speaker_id": "bob"})
        self.assertEqual(self.router.inputs[-1], ("in the office", ()))
        self.assertEqual(self.effects, [])

    async def test_after_a_reset_in_a_compound_no_tool_sees_the_previous_session(self):
        self.choose("turn on the light", LIGHT, ToolCall("light", {"room": "study"}))
        await self.run_turn("turn on the light", 1)
        self.choose("start over and power up", "needs_context")
        self.router.decisions.append([("conversation.reset", "start over"), (PC, "power up")])
        self.router.calls.append(Clarification("Which computer?", "power"))
        await self.run_turn("start over and power up", "a:stable")
        self.assertEqual(self.router.selections[-1][1], ())
        current = self.app.state.session
        count = len(self.router.inputs)
        await self.run_turn("start over and power up", current + ":stable", session=current)
        self.assertEqual(len(self.router.inputs), count)
