"""Behavior tests for listening feedback."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xupon.conversation.memory import ConversationMemory
from xupon.voice_interaction.turns.pipeline import (
    Conversation,
    SpeechOnset,
)
from tests.support.turns import FakeHost, FakeRuntime
from tests.support.recognition import FakeApi, SILENCE, VOICE, TaggedVad, capture
from xupon.voice_interaction.speech_input.transcription import (
    CommandTranscriber,
)


class ConversationAttentionTests(unittest.TestCase):
    def test_final_fragment_suppresses_waiting_phrase_regardless_of_endpoint(
        self,
    ) -> None:
        """Given a voice turn with an incomplete thought,
        When endpoint detection returns a final fragment,
        Then ordinary waiting speech stays suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L322-L346
        """

        def factory(api, emit, smart_turn):
            return CommandTranscriber(api, emit, capture, listening_feedback=True)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch(
                "xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime
            ),
        ):
            c = Conversation(
                lambda *args, **kwargs: None,
                FakeHost(),
                FakeApi(),
                answers=object(),
                voice=object(),
                config=dict(
                    audio_queue_chunks=4,
                    followup_seconds=10,
                    metrics_file=str(Path(folder) / "metrics.jsonl"),
                ),
                transcriber_factory=factory,
                onset=SpeechOnset(TaggedVad()),
                memory=ConversationMemory(),
            )
            try:
                for reason in ("semantic", "silence", "limit", "words"):
                    with self.subTest(reason=reason):
                        c.wake(c.sequence)
                        # Only the final transcript reveals the hesitation.
                        c.transcriber.text = "Tenho uma dúvida sobre viagens."
                        c.transcriber.capture.stop(reason)
                        c.transcriber._complete(
                            "done", text="Xupon, uma dúvida em... é..."
                        )
                        self.assertTrue(c.runtime.starts[-1].clarify)
                c.wake(c.sequence)
                c.transcriber.capture.stop("semantic")
                c.transcriber._complete("done", text="Qual é a capital do Brasil?")
                self.assertFalse(c.runtime.starts[-1].clarify)
            finally:
                c.close()

    def test_attention_keeps_capture_open_and_final_clarification_uses_same_context(
        self,
    ) -> None:
        """Given a voice turn with an incomplete thought,
        When an attention cue precedes the final clarification,
        Then capture remains open and the clarification belongs to the same context.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L348-L384
        """
        events, callbacks = [], []

        def factory(api, emit, smart_turn):
            return CommandTranscriber(api, emit, capture, listening_feedback=True)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch(
                "xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime
            ),
        ):
            memory = ConversationMemory()
            c = Conversation(
                lambda name, **fields: events.append(dict(event=name, **fields)),
                FakeHost(),
                FakeApi(),
                answers=object(),
                voice=object(),
                config=dict(
                    audio_queue_chunks=4,
                    followup_seconds=10,
                    metrics_file=str(Path(folder) / "metrics.jsonl"),
                ),
                transcriber_factory=factory,
                onset=SpeechOnset(TaggedVad()),
                memory=memory,
            )
            self.addCleanup(c.close)
            c.runtime.attention = lambda request_id, reason, valid: callbacks.append(
                valid
            )
            c.wake(0)
            c.feed(1, VOICE * 20)
            c.feed(2, SILENCE * 32)
            revision = c.transcriber.capture.voice_revision
            c._transcription(
                "listening_feedback", id=1, reason="pausa", revision=revision
            )
            self.assertTrue(callbacks[0]())
            self.assertTrue(c.busy)
            self.assertFalse(c.runtime.starts)
            self.assertFalse(memory.records)
            c.feed(3, VOICE * 4)
            self.assertFalse(callbacks[0]())
            c.transcriber.capture.stop("hesitation")
            c.transcriber._complete("done", text="Uma dúvida em")
            self.assertTrue(c.runtime.starts[0].clarify)
            session = memory.session_id
            c._publish("answer", id=1, phase="done", text="Uma dúvida sobre o quê?")
            c._publish("_response_complete", id=1, outcome="done")
            c.poll()
            self.assertIsNotNone(c.followup_deadline)
            c.wake(c.sequence, trigger="followup")
            c.transcriber._complete("done", text="Sobre aquela viagem.")
            self.assertEqual(memory.session_id, session)
            self.assertFalse(c.runtime.starts[-1].clarify)
            self.assertTrue(
                any(
                    t["text"] == "Uma dúvida sobre o quê?"
                    for t in c.runtime.starts[-1].history
                )
            )
