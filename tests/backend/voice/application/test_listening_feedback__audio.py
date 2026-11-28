"""Behavior tests for listening feedback."""

import asyncio
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import wave
from xupon.voice_interaction.turns.pipeline import (
    Metrics,
    ResponseRuntime,
    Turn,
)
from tests.support.turns import Answers, FakeHost, PCM, Voice, wait_until
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


class AttentionAudioTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        path = Path(self.folder.name) / "attention.wav"
        with wave.open(str(path), "wb") as writer:
            writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            writer.writeframes(PCM)
        self.bank = WaitingAudioBank(
            [dict(id="hmm", label="Hmm", path=path, purpose="listening")]
        )
        self.events = []
        self.host = FakeHost(auto_drain=False)
        self.runtime = ResponseRuntime(
            self.host,
            Answers(),
            Voice(),
            self.bank,
            lambda name, **fields: self.events.append(dict(event=name, **fields)),
        )
        self.addCleanup(self.runtime.close)

    def test_attention_is_cancelled_when_user_resumes_without_starting_a_response(
        self,
    ) -> None:
        """Given an active listening prompt,
        When the user speaks again,
        Then the attention cue stops and no answer starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L176-L184
        """
        valid = [True]
        self.runtime.attention(1, "pausa", lambda: valid[0])
        self.assertTrue(
            wait_until(lambda: any(e["event"] == "chime_played" for e in self.events))
        )
        self.assertIsNone(self.runtime.current)
        self.assertFalse(any(e["event"] in ("answer", "voice") for e in self.events))
        valid[0] = False
        self.assertTrue(wait_until(lambda: bool(self.host.cancels)))
        self.assertIsNone(self.host.active)

    def test_stale_attention_does_not_play(self) -> None:
        """Given an active listening prompt,
        When a delayed cue belongs to an obsolete turn,
        Then it stays silent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L186-L189
        """
        self.runtime.attention(1, "pausa", lambda: False)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.1), self.runtime.loop).result(
            1
        )
        self.assertFalse(self.host.begins)

    def test_spoken_attention_requires_echo_cancelled_full_duplex(self) -> None:
        """Given an active listening prompt,
        When the device lacks echo-cancelled full duplex,
        Then spoken attention is suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L191-L195
        """
        self.host.supports_barge_in = False
        self.runtime.attention(1, "pausa", lambda: True)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.1), self.runtime.loop).result(
            1
        )
        self.assertFalse(self.host.begins)

    def test_cooldown_and_space_cancel_attention(self) -> None:
        """Given an active listening prompt,
        When the cue is cooling down or space is pressed,
        Then duplicate or interrupted audio is suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L197-L209
        """
        self.runtime.attention(1, "pausa", lambda: True)
        self.assertTrue(
            wait_until(lambda: any(e["event"] == "chime_played" for e in self.events))
        )
        self.runtime.stop_voice()
        self.assertTrue(wait_until(lambda: bool(self.host.cancels)))
        self.runtime.attention(2, "outra pausa", lambda: True)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.1), self.runtime.loop).result(
            1
        )
        self.assertEqual(len(self.host.begins), 1)

        async def elapsed():
            self.runtime.last_chime = time.monotonic() - 2.6

        asyncio.run_coroutine_threadsafe(elapsed(), self.runtime.loop).result(1)
        self.runtime.attention(2, "nova pausa", lambda: True)
        self.assertTrue(wait_until(lambda: len(self.host.begins) == 2))

    def test_clarification_reaches_provider_without_ordinary_waiting_audio(
        self,
    ) -> None:
        """Given an active listening prompt,
        When the turn requests clarification,
        Then it reaches the provider without ordinary waiting audio.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L211-L229
        """
        calls = []

        class ClarifyingAnswers(Answers):
            async def stream(
                self, question, history, conversation_id=None, clarify=False
            ):
                calls.append((question, conversation_id, clarify))
                await asyncio.sleep(0.05)
                yield "Uma dúvida sobre o quê?"

        self.runtime.answers = ClarifyingAnswers()
        self.host.auto_drain = True
        self.bank.delay_s = 0
        self.bank.choose = Mock()
        self.runtime.start(
            Turn(
                1,
                "uma dúvida em",
                [],
                Metrics(1, "/dev/null"),
                conversation_id="same-session",
                clarify=True,
            )
        )
        self.assertTrue(
            wait_until(
                lambda: any(e["event"] == "_response_complete" for e in self.events)
            )
        )
        self.assertEqual(calls, [("uma dúvida em", "same-session", True)])
        self.bank.choose.assert_not_called()
        self.assertTrue(
            any(e["event"] == "voice" and e["phase"] == "done" for e in self.events)
        )
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["farewell_kind"], "incomplete")

    def test_waiting_preset_stays_blocked_until_semantic_decision(self) -> None:
        """Given an active listening prompt,
        When intent selection is pending,
        Then the waiting preset stays silent until the decision.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L231-L265
        """
        for intent in ("clarify", "answer", "tool"):
            with self.subTest(intent=intent):
                started, release, decided = (
                    threading.Event(),
                    threading.Event(),
                    threading.Event(),
                )
                self.addCleanup(release.set)

                class DecidingAnswers(Answers):
                    supports_response_intent = True

                    async def stream(self, question, history, on_intent=None):
                        started.set()
                        while not release.is_set():
                            await asyncio.sleep(0.01)
                        on_intent(intent)
                        decided.set()
                        await asyncio.sleep(
                            0.35
                        )  # Isolate this decision from the rule for text ready in under 300 ms.
                        yield (
                            "Qual informação está faltando?"
                            if intent == "clarify"
                            else "Resposta."
                        )

                self.runtime.answers = DecidingAnswers()
                self.host.auto_drain = True
                self.bank.delay_s = 0
                self.bank.choose = Mock(return_value=None)
                turn = Turn(
                    1,
                    "Não, o que eu quero, bem, é fazeeer...",
                    [],
                    Metrics(1, "/dev/null"),
                )
                self.events.clear()
                self.runtime.start(turn)
                self.assertTrue(started.wait(1))
                asyncio.run_coroutine_threadsafe(
                    asyncio.sleep(0.05), self.runtime.loop
                ).result(1)
                self.bank.choose.assert_not_called()
                release.set()
                self.assertTrue(decided.wait(1))
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            e["event"] == "_response_complete" for e in self.events
                        )
                    )
                )
                complete = next(
                    e for e in self.events if e["event"] == "_response_complete"
                )
                self.assertEqual(
                    complete["farewell_kind"],
                    "incomplete" if intent == "clarify" else "answered",
                )
                if intent == "clarify":
                    self.bank.choose.assert_not_called()
                    self.assertTrue(turn.clarify)
                else:
                    self.bank.choose.assert_called_once()
