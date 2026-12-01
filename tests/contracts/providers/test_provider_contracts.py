"""Exercise capability selection and a complete voice turn without credentials or devices."""

import json
from dataclasses import replace
import sqlite3
import httpx
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from tests.support.turns import FakeHost, Voice, wait_until
from tests.support.recognition import FakeApi, SILENCE, TaggedVad, VOICE, capture
from xupon.bootstrap.providers import Modes, ProviderSettings, Providers
from xupon.bootstrap.router import build_router
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import CalendarService, CalendarStore
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.tool_dispatch import FUNCTION, stream_with_research
from xupon.conversation.tools import ToolCall, ToolDecision, ToolServices
from xupon.voice_interaction.capture.onset import SpeechOnset
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from xupon.voice_interaction.turns.pipeline import Conversation
from xupon.voice_interaction.wake_word.policy import WakePolicy


class RecordedReply:
    async def stream(self, text, history, **context):
        yield "Recorded answer to " + text

    async def aclose(self):
        pass


class IntentProviderContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_cloud_intent_providers_resolve_models_independently(self) -> None:
        """Given a profile with a Kilo writer and an independently selected router,
        When Groq or OpenRouter is selected and a model override is supplied,
        Then the production factory uses that model and retains the writer choice.

        Source: docs/engineering/intent-routing.md#cloud-intent-providers
        """
        providers = (
            ("groq", "GroqIntentRouter", "openai/gpt-oss-20b"),
            (
                "openrouter",
                "OpenRouterIntentRouter",
                "baidu/ernie-5.5-flash-preview:free",
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for name, adapter, model in providers:
                with self.subTest(provider=name):
                    model_key = f"{name}_router_model"
                    profile = path / "providers.json"
                    profile.write_text(json.dumps({"llm": "kilo", "router": name}))
                    settings = ProviderSettings.load(path, {})
                    self.assertEqual(getattr(settings, model_key, None), model)
                    profile.write_text(
                        json.dumps(
                            {"llm": "kilo", "router": name, model_key: "org/profile"}
                        )
                    )
                    self.assertEqual(
                        getattr(ProviderSettings.load(path, {}), model_key),
                        "org/profile",
                    )
                    settings = ProviderSettings.load(
                        path, {f"XUPON_{model_key.upper()}": "org/override"}
                    )
                    router = build_router(None, settings=settings)
                    self.addAsyncCleanup(router.aclose)
                    self.assertEqual(type(router).__name__, adapter)
                    self.assertEqual(getattr(router, "model"), "org/override")
                    self.assertEqual(settings.llm, "kilo")


class PlaybackContractTests(unittest.TestCase):
    def test_groq_stt_is_selectable_in_both_modes(self) -> None:
        """Given Groq selected for speech recognition,
        When each worker mode opens its recognizer,
        Then it uses Whisper Large V3 with local endpointing.

        Source: docs/engineering/providers.md#groq-whisper-large-v3
        """
        with patch.object(
            ProviderSettings, "load", return_value=ProviderSettings(stt="groq")
        ):
            providers = Providers.from_config()
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                speech = providers.recognizer(project=None, streaming=streaming)
                self.addCleanup(speech.close)
                self.assertEqual(
                    (speech.provider, speech.model), ("groq", "whisper-large-v3")
                )
                self.assertEqual(speech.smart_turn, streaming)
                self.assertFalse(speech.provides_partials)

    def test_uncloseai_stt_is_selectable_in_both_modes(self) -> None:
        """Given the UncloseAI STT override and independently selected providers,
        When each worker mode constructs its recognizer,
        Then it selects Parakeet V3 without service credentials.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        with tempfile.TemporaryDirectory() as directory:
            settings = ProviderSettings.load(
                Path(directory),
                {"XUPON_STT_PROVIDER": "uncloseai", "XUPON_TTS_PROVIDER": "piper"},
            )
        with patch.object(ProviderSettings, "load", return_value=settings):
            providers = Providers.from_config()
        for streaming in (False, True):
            with (
                self.subTest(streaming=streaming),
                patch("xupon.adapters.stt.uncloseai.model.Parakeet") as parakeet,
            ):
                self.assertIn("uncloseai", providers.recognizers)
                speech = providers.recognizer(project=None, streaming=streaming)
                self.addCleanup(speech.close)
                parakeet.assert_called_once()
                self.assertEqual(speech.provider, "uncloseai")
                self.assertEqual(speech.model, "parakeet-tdt-0.6b-v3")
                self.assertEqual(
                    providers.synthesizer(streaming=streaming).provider, "piper"
                )

    def test_piper_is_selectable_in_both_modes(self) -> None:
        """Given a profile with independently selected recognition and reply providers,
        When Piper is enabled as TTS,
        Then both worker modes select Piper while preserving the other provider settings.

        Source: docs/engineering/providers.md
        """
        settings = ProviderSettings(stt="google", llm="kilo", tts="piper")
        with patch.object(ProviderSettings, "load", return_value=settings):
            providers = Providers.from_config()
        self.assertEqual(providers.settings, settings)
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                voice = providers.synthesizer(streaming=streaming)
                self.assertEqual(voice.provider, "piper")

    def test_replacement_drives_a_full_turn_without_terminal_or_vendor_clients(
        self,
    ) -> None:
        """Given a registry with synthetic providers,
        When a replacement provider handles a complete turn,
        Then the turn works without a terminal or vendor client.

        Source: docs/engineering/providers.md
        """
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "providers.json").write_text(
                json.dumps(
                    {
                        "stt": "recorded-mic",
                        "llm": "recorded-answer",
                        "tts": "unused",
                    }
                )
            )
            config = ProviderSettings.load(
                Path(directory), {"XUPON_TTS_PROVIDER": "recorded-voice"}
            )
            speech, host, voice = FakeApi(), FakeHost(), Voice()
            selected = Providers(
                config,
                {"recorded-mic": lambda project, streaming: speech},
                {"recorded-answer": Modes(lambda _: RecordedReply(), self.fail)},
                {"recorded-voice": Modes(lambda: voice, self.fail)},
            )
            events = []

            def emit(event, **fields):
                events.append(dict(event=event, **fields))

            conversation = Conversation(
                emit,
                host,
                selected.recognizer(project=None, streaming=True),
                selected.reply_generator(
                    project=None, streaming=True, voice_enabled=True
                ),
                selected.synthesizer(streaming=True),
                memory=ConversationMemory(),
                config=dict(
                    followup_seconds=10,
                    audio_queue_chunks=4,
                    metrics_file=str(Path(directory) / "metrics.jsonl"),
                ),
                onset=SpeechOnset(TaggedVad()),
                transcriber_factory=lambda api, callback, **options: CommandTranscriber(
                    api, callback, capture
                ),
            )
            try:
                wake = WakePolicy(0.9, 2, 2000, emit)
                for sequence, score in enumerate([0.1, 0.95, 0.99, 0.99], 1):
                    conversation.feed(sequence, SILENCE)
                    if wake.update(score):
                        self.assertTrue(conversation.wake(sequence))
                conversation.feed(5, VOICE * 20)
                conversation.feed(6, SILENCE * 32)
                self.assertTrue(speech.streams[0].finished)
                speech.streams[0].callback({"kind": "done", "text": "test question"})

                def finished():
                    conversation.poll()
                    return conversation.followup_deadline is not None

                self.assertTrue(wait_until(finished))
                turns = [e for e in events if e["event"] == "turn_started"]
                self.assertEqual([event["id"] for event in turns], [1])
                self.assertEqual(host.begins, host.finishes)
                self.assertTrue(host.writes)
                self.assertIn("test question", "".join(voice.text))
                self.assertTrue(
                    any(
                        e.get("phase") == "done"
                        and e.get("text") == "Recorded answer to test question"
                        for e in events
                        if e["event"] == "answer"
                    )
                )
            finally:
                conversation.close()

    def test_llm_and_tts_can_be_switched_one_at_a_time(self) -> None:
        """Given a registry with synthetic providers,
        When the writer or synthesizer is replaced independently,
        Then the other capability keeps its selected implementation.

        Source: docs/engineering/providers.md
        """
        speech, original, replacement = FakeApi(), RecordedReply(), RecordedReply()
        first_voice, second_voice = Voice(), Voice()
        settings = ProviderSettings(stt="stt", llm="model-a", tts="voice-a")
        base = Providers(
            settings,
            {"stt": lambda *args: speech},
            {
                "model-a": Modes(lambda _: original, self.fail),
                "model-b": Modes(lambda _: replacement, self.fail),
            },
            {
                "voice-a": Modes(lambda: first_voice, self.fail),
                "voice-b": Modes(lambda: second_voice, self.fail),
            },
        )
        for overrides, reply, voice in (
            ({"llm": "model-b"}, replacement, first_voice),
            ({"tts": "voice-b"}, original, second_voice),
        ):
            with self.subTest(overrides):
                selected = replace(base, settings=replace(settings, **overrides))
                self.assertIs(selected.recognizer(project=None, streaming=True), speech)
                self.assertIs(
                    selected.reply_generator(
                        project=None, streaming=True, voice_enabled=True
                    ),
                    reply,
                )
                self.assertIs(selected.synthesizer(streaming=True), voice)

    def test_disabled_capabilities_do_not_construct_or_validate_other_factories(
        self,
    ) -> None:
        """Given a registry with synthetic providers,
        When a capability is disabled,
        Then unrelated factories are neither constructed nor validated.

        Source: docs/engineering/providers.md
        """
        mode = ProviderSettings(stt="local", tts="unknown-voice")
        marker = FakeApi()
        providers = Providers(
            mode, {"local": lambda project, streaming: marker}, {}, {}
        )
        self.assertIs(providers.recognizer(project=None, streaming=False), marker)
        with self.assertRaisesRegex(ValueError, "Unknown TTS provider"):
            providers.synthesizer(streaming=False)


class ToolContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_replacement_model_can_select_and_consume_a_tool_result(self) -> None:
        """Given a replacement reply provider,
        When the model selects a tool,
        Then the selected tool's result can be consumed by the model.

        Source: docs/engineering/providers.md
        """
        requests = []

        class RecordedModel:
            complete = True

            async def decide(self, instructions, declarations, token_limit):
                self.names = [d["name"] for d in declarations]
                return ToolDecision(
                    (ToolCall(FUNCTION, {"consulta": "public query"}, "request-1"),),
                    (),
                    True,
                )

            async def finish(self, call, result, instruction, reply_schema):
                requests.append((call.identifier, result["text"]))
                yield "Final reply"

        class RecordedSearch:
            async def search(self, query):
                requests.append(query)
                return {"text": "recorded result", "sources": []}

        model = RecordedModel()
        output = [
            item
            async for item in stream_with_research(
                ToolServices(research=RecordedSearch()), model
            )
        ]
        self.assertIn(FUNCTION, model.names)
        self.assertEqual(output[-1], "Final reply")
        self.assertEqual(requests, ["public query", ("request-1", "recorded result")])

    async def test_replacement_model_creates_a_calendar_event_via_the_same_business_rules(
        self,
    ) -> None:
        """Given a replacement reply provider,
        When the model requests calendar creation,
        Then the existing calendar business rules govern the committed event.

        Source: docs/engineering/providers.md
        """

        class CalendarModel:
            complete = True

            async def decide(self, instructions, declarations, token_limit):
                call = ToolCall(
                    "calendario",
                    {
                        "acao": "criar",
                        "data": "2031-05-16",
                        "titulo": "Community meeting",
                        "hora": "10:30",
                    },
                )
                return ToolDecision((call,), (), True)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calendar.sqlite3"
            calendar = CalendarService(
                CalendarStore(path),
                BrasilAPI(httpx.MockTransport(lambda _: httpx.Response(200, json=[]))),
            )
            results = [
                item
                async for item in stream_with_research(
                    ToolServices(calendar=calendar), CalendarModel()
                )
            ]
            self.assertEqual(
                [item["phase"] for item in results if isinstance(item, dict)],
                ["searching", "done"],
            )
            self.assertIn("Community meeting", results[-1])
            with sqlite3.connect(path) as db:
                self.assertEqual(
                    db.execute("SELECT title FROM events").fetchall(),
                    [("Community meeting",)],
                )
