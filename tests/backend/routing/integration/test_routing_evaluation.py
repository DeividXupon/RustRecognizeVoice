"""Exercise the live evaluation driver with simulated cloud providers and immutable fixtures."""

from tests.support import CHECKOUT
import importlib.util
import sys
import unittest
from unittest.mock import patch
from xupon.conversation.routing.contracts import RouteStep, RoutingError
from xupon.conversation.tools import ToolCall

SCRIPTS = CHECKOUT / "scripts"
sys.path.insert(0, str(SCRIPTS))

try:
    from routing_evaluation import Call, FixtureTurn, Observation, score

    spec = importlib.util.spec_from_file_location(
        "xupon_evaluate_routing", SCRIPTS / "evaluate-routing.py"
    )
    benchmark = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(benchmark)
finally:
    sys.path.remove(str(SCRIPTS))


class ScriptedRouter:
    async def classify(self, text, routes, context=()):
        if text == "Broken":
            raise RoutingError("synthetic failure")
        if text == "Unclear":
            return (RouteStep("clarify", text, "What do you mean?"),)
        return (
            RouteStep(
                "needs_context" if text == "Yes" else "conversation.answer", text
            ),
        )

    async def aclose(self):
        pass


class Writer:
    def __init__(self):
        self.seen = []

    async def write(self, text, history=(), evidence=None):
        self.seen.append(tuple(item["text"] for item in history))
        yield "Variant-specific generated text"

    async def aclose(self):
        pass


class Voice:
    def __init__(self):
        self.closed = False

    async def stream(self, words):
        async for text in words:
            if text:
                yield b"simulated audio"

    async def aclose(self):
        self.closed = True


class Scoring(unittest.TestCase):
    def test_error_never_counts_as_a_success_and_extra_and_wrong_arguments_count(
        self,
    ) -> None:
        """Given a scenario with expected actions and arguments,
        When an error, extra operation or wrong argument is scored,
        Then the evaluation counts the divergence instead of a success.

        Source: docs/engineering/intent-routing.md#evaluate-the-router
        """
        no_action = FixtureTurn(
            "hello", "oi", "Hello", "Olá", ("conversation.answer",), (), False
        )
        error = Observation(
            0, 0, no_action, no_action.routes, (), (), False, "RoutingError", 10
        )
        paris = Call.capture("consultar_clima", {"local": "Paris", "dias_a_frente": 0})
        wrong = Call.capture(
            "consultar_clima", {"local": "Paris", "dias_a_frente": 0, "pais": "US"}
        )
        search = Call.capture("consultar_web", {"consulta": "Paris transit updates"})
        required = FixtureTurn(
            "both",
            "ambos",
            "Ok",
            "Ok",
            ("tools.weather", "research.web"),
            (paris, search),
            False,
        )
        slipped = Observation(
            1, 0, required, required.routes, (search, wrong, search), (), True, "", 100
        )
        swapped = Observation(
            2, 0, required, required.routes, (search, paris), (), False, "", 120
        )
        summary = score([error, slipped, swapped])
        self.assertEqual(summary["correct_paths"], 2)
        self.assertEqual(summary["correct_ordered_calls_and_arguments"], 0)
        self.assertEqual(summary["correct_turns"], 0)
        self.assertEqual(summary["unexpected_or_duplicate_calls"], 2)
        self.assertEqual(summary["missed_calls"], 1)
        self.assertEqual(summary["errors"], {"RoutingError": 1})
        self.assertEqual(summary["audio_turns"], 2)
        self.assertEqual(summary["p95_first_audio_ms"], 120)


class Driver(unittest.IsolatedAsyncioTestCase):
    async def test_two_records_resolve_the_same_speakers_city_after_an_unrelated_turn(
        self,
    ) -> None:
        """Given a synthetic evaluation dialogue,
        When the same speaker refers to a city after an unrelated turn,
        Then two context records allow the expected city to be resolved.

        Source: docs/engineering/intent-routing.md#evaluate-the-router
        """
        dialogue = benchmark.load_dialogues(benchmark.CORPUS)[-1]

        class SubjectRouter(ScriptedRouter):
            async def classify(self, text, routes, context=()):
                if text == dialogue[0].en:
                    return (
                        RouteStep("conversation.answer", text, entities=("Paris",)),
                    )
                if text == dialogue[1].en:
                    return (RouteStep("conversation.answer", text),)
                if any("Paris" in row.get("subjects", []) for row in context):
                    return (RouteStep("tools.weather", text),)
                return (RouteStep("needs_context", text),)

            async def select(self, step, tools, context=(), hints=""):
                city = next(
                    row["subjects"][0] for row in context if row.get("subjects")
                )
                return ToolCall("consultar_clima", {"local": city, "dias_a_frente": 0})

        with (
            patch(
                "xupon.bootstrap.router.build_router",
                side_effect=lambda _: SubjectRouter(),
            ),
            patch(
                "xupon.adapters.llm.gemini.text.GeminiTextWriter", return_value=Writer()
            ),
        ):
            one = await benchmark.run_variant("1", (dialogue,), "en", "test", False)
            two = await benchmark.run_variant("2", (dialogue,), "en", "test", False)
        self.assertEqual(one[-1].routes, ("conversation.answer",))
        self.assertEqual(one[-1].calls, ())
        self.assertEqual(two[-1].routes, dialogue[-1].routes)
        self.assertEqual(two[-1].calls, dialogue[-1].calls)
        self.assertEqual(score(two)["correct_turns"], len(dialogue))

    async def test_new_live_path_uses_reference_history_audio_and_marks_recovered_router_errors(
        self,
    ) -> None:
        """Given a synthetic evaluation dialogue,
        When the isolated-router variant recovers from a router error,
        Then generated fallback uses reference history, reaches audio and retains routing evidence.

        Source: docs/engineering/intent-routing.md#evaluate-the-router
        """
        first = FixtureTurn(
            "Hello",
            "Olá",
            "Reference one",
            "Referência um",
            ("conversation.answer",),
            (),
            False,
        )
        second = FixtureTurn(
            "Good morning",
            "Bom dia",
            "Reference two",
            "Referência dois",
            ("conversation.answer",),
            (),
            False,
        )
        missing = FixtureTurn(
            "Yes", "Sim", "Reply", "Resposta", ("conversation.answer",), (), False
        )
        failed = FixtureTurn(
            "Broken", "Falha", "Reply", "Resposta", ("conversation.answer",), (), False
        )
        unclear = FixtureTurn(
            "Unclear",
            "Ambíguo",
            "Reply",
            "Resposta",
            ("conversation.answer",),
            (),
            False,
        )
        writer, voice = Writer(), Voice()
        fake = ScriptedRouter()
        with (
            patch("xupon.bootstrap.router.build_router", return_value=fake),
            patch(
                "xupon.adapters.llm.gemini.text.GeminiTextWriter", return_value=writer
            ),
            patch(
                "xupon.adapters.tts.elevenlabs.streaming.ElevenStreamingVoice",
                return_value=voice,
            ),
        ):
            rows = await benchmark.run_variant(
                "2",
                ((first, second), (missing,), (failed,), (unclear,)),
                "en",
                "test-project",
                True,
            )
        self.assertEqual(writer.seen, [(), ("Hello", "Reference one"), (), (), ()])
        self.assertEqual(rows[2].classified, (("needs_context",),))
        self.assertEqual(rows[2].routes, ("conversation.answer",))
        self.assertFalse(rows[2].clarified)
        self.assertEqual(rows[3].error, "RoutingError")
        self.assertEqual(rows[4].classified, (("clarify",),))
        self.assertEqual(rows[4].routes, ("conversation.answer",))
        self.assertFalse(rows[4].clarified)
        self.assertEqual(score(rows)["correct_turns"], 4)
        self.assertTrue(voice.closed)
        self.assertTrue(all(row.first_audio_ms is not None for row in rows))

    async def test_previous_live_path_infers_plain_text_clarification_and_tool_paths_from_observations(
        self,
    ) -> None:
        """Given a synthetic evaluation dialogue,
        When the legacy variant returns text, clarification or tools,
        Then reported paths are derived from observed outputs and actual calls.

        Source: docs/engineering/intent-routing.md#evaluate-the-router
        """
        speakers = []

        class Previous:
            def __init__(self, project, *, voice_enabled, research, weather):
                self.tools = research

            async def stream(self, text, history, conversation_id, on_intent, speaker):
                speakers.append(dict(speaker))
                if text == "Yes":
                    on_intent("clarify")
                if text == "Search":
                    await self.tools.search("Paris transit updates")
                yield "Recorded reply"

            async def aclose(self):
                pass

        search = Call.capture("consultar_web", {"consulta": "Paris transit updates"})
        turns = (
            FixtureTurn(
                "Hello", "Olá", "Hi", "Oi", ("conversation.answer",), (), False
            ),
            FixtureTurn("Yes", "Sim", "What?", "O quê?", ("clarify",), (), True),
            FixtureTurn(
                "Search", "Pesquise", "OK", "OK", ("research.web",), (search,), False
            ),
        )
        with patch(
            "xupon.adapters.llm.gemini.streaming.GoogleStreamingAnswers", Previous
        ):
            rows = await benchmark.run_variant("previous", (turns,), "en", "x", False)
        self.assertEqual(score(rows)["correct_turns"], 3)
        self.assertEqual(score(rows)["audio_turns"], 0)
        self.assertEqual(
            speakers,
            [{"phase": "known", "speaker_id": "synthetic-benchmark-speaker"}]
            * len(turns),
        )
