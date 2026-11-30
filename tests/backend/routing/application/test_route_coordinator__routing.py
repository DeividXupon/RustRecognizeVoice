"""Exercise ordered execution with synthetic requests and observable device calls."""

import asyncio
from contextlib import aclosing
from xupon.conversation.routing.contracts import (
    SUMMARY_FIELD,
    Clarification,
    RouteStep,
    TopicNote,
)
from xupon.conversation.tools import ToolCall
from tests.support.router import LIGHT, PC
from tests.support.route_coordinator import (
    RouteCoordinatorFixture,
)


class RouteCoordinatorTests(RouteCoordinatorFixture):
    async def test_irrelevant_history_never_activates_again_in_either_language(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a greeting follows an activation in English or Portuguese,
        Then the answer does not activate the earlier device again.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        for lang, activate, hello in (
            ("en", "turn on the living room light", "how are you?"),
            ("pt", "acenda a luz da sala", "você está bem?"),
        ):
            self.choose(activate, LIGHT, ToolCall("light", {"room": "living room"}))
            await self.run_turn(activate, 1, session=lang)
            self.choose(hello, "conversation.answer")
            self.assertEqual(await self.run_turn(hello, 2, session=lang), ["reply"])
            self.assertEqual(self.router.inputs[-1][0], hello)
            self.assertEqual(self.router.inputs[-1][1][0]["path"], LIGHT)
            self.assertEqual(self.writes[-1], (hello, None))
        self.assertEqual(self.effects, [("light", {"room": "living room"})] * 2)
        self.assertEqual([i[2] for i in self.router.selections], [["light"], ["light"]])

    async def test_same_session_followup_starts_with_at_most_four_recent_records(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a follow-up arrives after five completed turns,
        Then its first classification receives the four newest records in order.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        for i, room in enumerate(("kitchen", "living room", "hall", "office", "den")):
            text = "switch on " + room
            self.choose(text, LIGHT, ToolCall("light", {"room": room}))
            await self.run_turn(text, i)
        text = "e a do quarto?"
        self.choose(text, LIGHT, ToolCall("light", {"room": "quarto"}))
        await self.run_turn(text, 5)
        records = self.router.inputs[-1][1]
        self.assertEqual(
            [r["entities"] for r in records],
            [{"room": room} for room in ("living room", "hall", "office", "den")],
        )
        self.assertEqual(self.effects[-1], ("light", {"room": "quarto"}))
        self.choose("sim", "needs_context")
        await self.run_turn("sim", 1, session="other")
        self.assertEqual(len(self.effects), 6)

    async def test_summary_merges_useful_topic_notes_and_clears_with_the_session(
        self,
    ) -> None:
        """Given an unidentified speaker and related public questions mixed with small talk,
        When the speaker requests more context,
        Then the retry gets one topic with both details, scoped to the active session and speaker.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        speaker = {"phase": "unknown"}
        initial = "Tell me about LEGO Marvel"
        self.router.decisions.append(
            [RouteStep("conversation.answer", initial, entities=("LEGO Marvel",))]
        )
        await self.run_turn(initial, 0, speaker=speaker)
        for index, (text, note) in enumerate(
            (
                (
                    "Which heroes can you play?",
                    TopicNote("LEGO Marvel", "Asked about playable heroes"),
                ),
                (
                    "And the Fantastic Four?",
                    TopicNote("Lego Marvel", "Asked about the Fantastic Four"),
                ),
                ("Thanks!", None),
                (
                    "Playable heroes again?",
                    TopicNote("LEGO Marvel", "Asked about playable heroes"),
                ),
            ),
            start=1,
        ):
            self.router.decisions.append(
                [RouteStep("conversation.answer", text, topic=note)]
            )
            await self.run_turn(text, index, speaker=speaker)

        self.choose("How do they play?", "needs_context")
        self.choose("How do they play?", "conversation.answer")
        await self.run_turn("How do they play?", 5, speaker=speaker)
        self.assertFalse(any(SUMMARY_FIELD in r for r in self.router.inputs[-2][1]))
        self.assertEqual(
            self.router.inputs[-1][1][-1][SUMMARY_FIELD],
            "- LEGO Marvel: Asked about playable heroes; Asked about the Fantastic Four",
        )
        known = {"phase": "known", "speaker_id": "synthetic-speaker"}
        for session, reader in (("a", known), ("other", speaker)):
            self.choose("How do they play?", "needs_context")
            self.choose("How do they play?", "conversation.answer")
            await self.run_turn("How do they play?", 6, session=session, speaker=reader)
            self.assertFalse(any(SUMMARY_FIELD in r for r in self.router.inputs[-1][1]))
            self.router.decisions.clear()

    async def test_summary_retains_new_topics_within_1350_characters(self) -> None:
        """Given enough accented topic notes to exceed the session limit,
        When the router requests the summary,
        Then recent whole bullets fit within 1350 characters, including separators.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        speaker = {"phase": "known", "speaker_id": "synthetic-speaker"}
        for index in range(12):
            text = f"Assunto {index}"
            topic = TopicNote(text, "pôr do sol " * 14 + "público")
            self.router.decisions.append(
                [RouteStep("conversation.answer", text, topic=topic)]
            )
            await self.run_turn(text, index, speaker=speaker)
        self.choose("E aquele anterior?", "needs_context")
        self.choose("E aquele anterior?", "conversation.answer")
        await self.run_turn("E aquele anterior?", 12, speaker=speaker)
        summary = self.router.inputs[-1][1][-1][SUMMARY_FIELD]
        self.assertLessEqual(len(summary), 1350)
        self.assertTrue(summary.startswith("- Assunto 11:"))
        self.assertNotIn("- Assunto 0:", summary)
        self.assertTrue(
            all(
                line.startswith("- Assunto ") and line.endswith("público")
                for line in summary.splitlines()
            )
        )

    async def test_execute_two_requests_then_resume_only_missing_step_and_tail(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a compound request pauses for a missing argument,
        Then its completed prefix executes once and only the pending step and tail resume.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.router.decisions.append(
            [
                (LIGHT, "turn on the light"),
                (PC, "turn on my computer"),
                (LIGHT, "turn on the bedroom light"),
            ]
        )
        self.router.calls.extend(
            [
                ToolCall("light", {"room": "living"}),
                Clarification("Which computer?", "power", {}),
            ]
        )
        parts = await self.run_turn(
            "turn on the light and turn on my computer and turn on the bedroom light", 1
        )
        self.assertEqual(parts[-1], "Which computer?")
        self.assertEqual(self.effects, [("light", {"room": "living"})])
        self.choose("study", "needs_context")
        self.router.decisions.append([RouteStep(PC, "study", resumes_pending=True)])
        self.router.calls.append(ToolCall("power", {"room": "study"}))
        self.router.calls.append(ToolCall("light", {"room": "bedroom"}))
        await self.run_turn("study", 2)
        self.assertEqual(
            self.effects,
            [
                ("light", {"room": "living"}),
                ("power", {"room": "study"}),
                ("light", {"room": "bedroom"}),
            ],
        )
        self.assertEqual(self.router.inputs[-1][1][-1]["outcome"], "pending")

    async def test_clarify_unavailable_and_bad_calls_fail_before_any_external_effect(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a step is unavailable, unclear or contains invalid calls,
        Then the invalid plan produces no external effect.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.assertTrue(await self.run_turn("uhm", 1, clarify=True))
        self.assertFalse(self.router.inputs)
        self.choose("unlock my car", "unavailable")
        self.assertTrue(await self.run_turn("unlock my car", 2))
        for i, call in enumerate(
            (ToolCall("power", {"room": "x"}), ToolCall("light", {"target": "x"}))
        ):
            self.router.decisions.append([(PC, "power on"), (LIGHT, "light on")])
            self.router.calls.extend([ToolCall("power", {"room": "x"}), call])
            self.assertTrue(await self.run_turn("power on and light on", 3 + i))
        self.router.decisions.append(TimeoutError())
        self.assertTrue(await self.run_turn("another request", 10))
        self.assertEqual(self.effects, [])
        self.assertEqual(
            self.writes,
            [
                ("uhm", None),
                ("power on and light on", None),
                ("power on and light on", None),
            ],
        )

    async def test_duplicate_after_failed_writer_or_cancel_does_not_call_device_again(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a dispatched turn is retried after writer failure or cancellation,
        Then the device receives its command exactly once.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """

        async def broken_writer(text, evidence):
            raise RuntimeError("writer failed after dispatch")
            yield

        self.choose("ligue a luz", LIGHT, ToolCall("light", {"room": "sala"}))
        with self.assertRaises(RuntimeError):
            await self.run_turn("ligue a luz", 1, writer=broken_writer)
        await self.run_turn("ligue a luz", 1)
        self.router.decisions.append([(LIGHT, "light"), (PC, "computer")])
        self.router.calls.extend(
            [
                ToolCall("light", {"room": "kitchen"}),
                ToolCall("power", {"room": "office"}),
            ]
        )
        async with aclosing(self.stream("light and computer", 2)) as stream:
            self.assertEqual(await anext(stream), "reply")
        await self.run_turn("light and computer", 2)
        self.assertEqual([name for name, _ in self.effects], ["light", "light"])

    async def test_superseding_a_turn_while_selecting_drops_every_old_action(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a new turn supersedes one still selecting arguments,
        Then no action from the obsolete selection executes.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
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

    async def test_reset_clears_references_and_rejects_delayed_duplicate_old_session(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a delayed duplicate arrives after context reset,
        Then old references are gone and the previous session cannot execute again.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.choose("light on", LIGHT, ToolCall("light", {"room": "living"}))
        await self.run_turn("light on", 1)
        self.choose("start a new conversation", "conversation.reset")
        parts = await self.run_turn("start a new conversation", 2)
        new_id = next(
            p["session_id"]
            for p in parts
            if isinstance(p, dict) and p["event"] == "routed_reset"
        )
        await self.run_turn("light on", 1)
        self.choose("again", "needs_context")
        await self.run_turn("again", 3, session=new_id)
        self.assertEqual(self.effects, [("light", {"room": "living"})])
        self.assertEqual(self.router.inputs[-1], ("again", ()))

    async def test_new_request_in_the_same_branch_drops_old_unstarted_tail(
        self,
    ) -> None:
        """Given an isolated router with observable device calls,
        When a new request targets a branch with an unstarted tail,
        Then the earlier tail is discarded.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.router.decisions.append([(PC, "power up"), (LIGHT, "turn on the light")])
        self.router.calls.append(Clarification("Which room?", "power"))
        await self.run_turn("power up and turn on the light", 1)
        self.choose(
            "power up the office computer", PC, ToolCall("power", {"room": "office"})
        )
        await self.run_turn("power up the office computer", 2)
        self.assertEqual(self.effects, [("power", {"room": "office"})])
