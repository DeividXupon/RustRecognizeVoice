"""Exercise recovery from a noisy transcript under the existing routing lease."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

from tests.support.route_coordinator import RouteCoordinatorFixture
from tests.support.router import PC
from xupon.conversation.routing.contracts import (
    SUMMARY_FIELD,
    Clarification,
    RouteStep,
    RouterUnavailable,
    RoutingError,
    TopicNote,
)
from xupon.conversation.routing.coordinator import spoken
from xupon.conversation.routing.recovery import TranscriptRecovery, read_recovery
from xupon.conversation.tools import ToolCall, ToolServices

ORIGINAL = "Como é a arquitetura de Lis boa?"
CORRECTED = "Como é a arquitetura de Lisboa?"


class TranscriptRecoveryTests(RouteCoordinatorFixture):
    """Verify the optional repair and the existing response for rejected proposals."""

    def setUp(self):
        """Give the otherwise unchanged recording router a recovery operation."""
        super().setUp()
        self.recover = AsyncMock(return_value=None)
        self.router.recover_transcript = self.recover

    async def test_repairs_unclear_stt_with_scoped_context_before_replying(self):
        """Given a public topic from the current speaker and a corrupted place name,
        When the original classification asks for general clarification,
        Then recovery uses scoped context and the writer receives the corrected request once.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        speaker = {"phase": "known", "speaker_id": "reader"}
        topic = "Fale sobre Lisboa"
        self.router.decisions.append(
            [
                RouteStep(
                    "conversation.answer",
                    topic,
                    topic=TopicNote("Lisboa", "Asked about its history"),
                )
            ]
        )
        await self.run_turn(topic, 1, speaker=speaker)
        self.router.decisions.append(
            [RouteStep("clarify", ORIGINAL, spoken("clarify"))]
        )
        self.recover.return_value = TranscriptRecovery(
            CORRECTED, (RouteStep("conversation.answer", CORRECTED),)
        )
        self.assertEqual(await self.run_turn(ORIGINAL, 2, speaker=speaker), ["reply"])
        self.recover.assert_awaited_once()
        source, _, context = self.recover.await_args.args
        self.assertEqual(source, ORIGINAL)
        self.assertIn("Lisboa", context[-1][SUMMARY_FIELD])
        self.assertEqual(self.writes, [(topic, None), (CORRECTED, None)])
        self.assertEqual([text for text, _ in self.router.inputs], [topic, ORIGINAL])

    async def test_falls_back_to_the_writer_without_repeating_recovery_or_guessing_a_change(
        self,
    ):
        """Given an unclear or hesitant utterance and an uncertain or state-changing repair,
        When recovery returns no clear plan or would change device state,
        Then the writer receives the original transcript and no command or second repair is attempted.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        for turn, candidate, hesitation in (
            (1, None, False),
            (2, TranscriptRecovery(CORRECTED, (RouteStep(PC, CORRECTED),)), True),
        ):
            if not hesitation:
                self.router.decisions.append(RoutingError("Unresolved request"))
            self.recover.return_value = candidate
            self.assertEqual(
                await self.run_turn(ORIGINAL, turn, clarify=hesitation),
                ["reply"],
            )
        self.assertEqual(self.recover.await_count, 2)
        self.assertEqual(self.router.selections, [])
        self.assertEqual(self.effects, [])
        self.assertEqual(self.writes, [(ORIGINAL, None), (ORIGINAL, None)])

    async def test_recovered_forecast_uses_validated_arguments_once(self):
        """Given a hesitant transcript with a clear read-only repair,
        When the router selects a forecast for the corrected place,
        Then the forecast receives the validated arguments and the writer uses that result.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        raw = "Como está o tempo em Lis boa?"
        text = "Como está o tempo em Lisboa?"
        arguments = {"local": "Lisboa", "dias_a_frente": 0}
        service_result = {"temperature_c": 18}
        weather = Mock(forecast=AsyncMock(return_value=service_result))
        self.recover.return_value = TranscriptRecovery(
            text, (RouteStep("tools.weather", text),)
        )
        self.router.calls.append(ToolCall("consultar_clima", arguments))
        stream = self.app.stream(
            raw,
            writer=self.write,
            services=ToolServices(weather=weather),
            conversation_id="a",
            turn_id=1,
            clarify=True,
        )
        self.assertEqual([item async for item in stream][-1], "reply")
        weather.forecast.assert_awaited_once_with(arguments)
        self.assertEqual(self.writes[0][0], text)
        self.assertEqual(self.writes[0][1]["result"], service_result)
        self.recover.assert_awaited_once()

    async def test_invalid_recovered_tool_arguments_fall_back_to_the_writer(self):
        """Given a plausible repair and schema-valid but unusable forecast arguments,
        When the feature rejects those arguments during planning,
        Then the writer receives the original transcript and the forecast service is untouched.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        weather = Mock(forecast=AsyncMock())
        self.recover.return_value = TranscriptRecovery(
            CORRECTED, (RouteStep("tools.weather", CORRECTED),)
        )
        self.router.calls.append(
            ToolCall("consultar_clima", {"local": "Lisboa\n", "dias_a_frente": 0})
        )
        stream = self.app.stream(
            ORIGINAL,
            writer=self.write,
            services=ToolServices(weather=weather),
            conversation_id="a",
            turn_id=1,
            clarify=True,
        )
        self.assertEqual([item async for item in stream], ["reply"])
        self.assertEqual(self.writes, [(ORIGINAL, None)])
        weather.forecast.assert_not_awaited()

    async def test_preserves_targeted_questions_and_router_unavailability(self):
        """Given a known missing argument or an unreachable intent provider,
        When normal routing asks for the argument or reports provider failure,
        Then recovery is skipped and the original result is used.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        text = "Ligue o computador"
        self.choose(text, PC, Clarification("Qual computador?", "power"))
        self.assertEqual(await self.run_turn(text, 1), ["Qual computador?"])
        self.router.decisions.append(RouterUnavailable("Fixture rate limit"))
        with self.assertRaises(RouterUnavailable):
            await self.run_turn(ORIGINAL, 2)
        self.recover.assert_not_awaited()

    async def test_superseded_repair_cannot_reply_to_a_new_turn(self):
        """Given an intent repair in progress,
        When a newer voice turn supersedes it before the candidate returns,
        Then the old request publishes no reply and the newer request succeeds.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        started, release = asyncio.Event(), asyncio.Event()

        async def repair(*args):
            """Pause the model while another turn claims the coordinator."""
            started.set()
            await release.wait()
            return TranscriptRecovery(
                CORRECTED, (RouteStep("conversation.answer", CORRECTED),)
            )

        self.recover.side_effect = repair
        old = asyncio.create_task(self.run_turn(ORIGINAL, 1, clarify=True))
        try:
            await asyncio.wait_for(started.wait(), 0.5)
            self.choose("Oi", "conversation.answer")
            self.assertEqual(await self.run_turn("Oi", 2), ["reply"])
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await old
            self.assertEqual(self.writes, [("Oi", None)])
        finally:
            old.cancel()
            await asyncio.gather(old, return_exceptions=True)

    def test_verifies_exact_words_and_keeps_numbers_and_negations(self):
        """Given one grounded word split and alternatives that rewrite protected details,
        When recovery validates proposed edits and route text,
        Then only the grounded correction passes and unaffected text stays verbatim.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        original = "Não compare Lis boa com a cidade 12."
        corrected = "Não compare Lisboa com a cidade 12."
        for source, replacement in (
            ("Lis boa", "Lisboa"),
            ("Não", "Nao"),
            ("12", "13"),
            ("cidade", "senha"),
            ("boa", "Lisboa"),
        ):
            with self.subTest(source=source):
                payload = json.dumps(
                    {
                        "edits": [{"source": source, "replacement": replacement}],
                        "decision": {
                            "steps": [
                                {"path": "conversation.answer", "text": corrected}
                            ]
                        },
                    }
                )
                if source == "Lis boa":
                    repair = read_recovery(payload, original, (), ())
                    self.assertEqual(repair.text, corrected)
                else:
                    with self.assertRaises(RoutingError):
                        read_recovery(payload, original, (), ())
