"""Behavior tests for listening feedback."""

import unittest
from tests.support.recognition import FakeApi, SILENCE, VOICE, capture
from xupon.voice_interaction.speech_input.transcription import (
    CommandTranscriber,
    unfinished_thought,
)


from tests.support.listening import Detector


class ListeningTests(unittest.TestCase):
    def setUp(self):
        self.events, self.now = [], 0.0
        self.api = FakeApi()
        self.worker = CommandTranscriber(
            self.api,
            lambda name, **fields: self.events.append(dict(event=name, **fields)),
            capture,
            clock=lambda: self.now,
            listening_feedback=True,
        )
        self.worker.smart_turn = True
        self.worker.turn_detector = Detector(0.9)
        self.addCleanup(self.worker.shutdown)
        self.worker.start(1, 0)

    def feed(self, pcm, frames):
        for _ in range(frames):
            self.now += 0.032
            self.worker.feed(self.worker.last_sequence + 1, pcm)
            self.worker.poll()

    def partial(self, text):
        self.api.streams[-1].callback(dict(kind="partial", text=text))
        self.worker.poll()

    def test_conservative_text_hints_do_not_treat_short_answers_as_fragments(
        self,
    ) -> None:
        """Given a recognizer listening for the end of a turn,
        When short answers are checked for hesitation,
        Then complete short answers are distinguished from fragments.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L72-L80
        """
        for text in (
            "com com uma dúvida em... é...",
            "Tenho uma dúvida",
            "Eu queria",
            "Xupon, uma dúvida em.",
            "é...",
            "Me ajuda com",
        ):
            with self.subTest(text=text):
                self.assertTrue(unfinished_thought(text))
        for text in (
            "Sim",
            "Não",
            "Ok",
            "Pode continuar",
            "Qual a capital do Brasil?",
            "Quanto é dois mais dois?",
            "O que é?",
            "Meu nome é Alex",
        ):
            with self.subTest(text=text):
                self.assertFalse(unfinished_thought(text))

    def test_fragment_keeps_same_stream_open_after_attention_and_clarifies_at_eight_seconds(
        self,
    ) -> None:
        """Given a recognizer listening for the end of a turn,
        When an incomplete phrase is followed by an eight-second pause,
        Then the same stream stays open for attention and ends in clarification.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L82-L104
        """
        self.feed(VOICE, 20)
        self.partial("com com uma dúvida em... é...")
        self.feed(SILENCE, 78)  # At 2496 ms the cue must still be silent.
        self.assertFalse(any(e["event"] == "listening_feedback" for e in self.events))
        self.feed(SILENCE, 1)  # First block after 2.5 seconds.
        attention = [e for e in self.events if e["event"] == "listening_feedback"]
        self.assertEqual(len(attention), 1)
        self.assertFalse(self.api.streams[0].finished)
        self.assertFalse(self.worker.capture.done)
        self.feed(SILENCE, 78)  # At 2496 ms since the cue, a repeat is still premature.
        self.assertEqual(
            sum(e["event"] == "listening_feedback" for e in self.events), 1
        )
        self.feed(SILENCE, 1)
        self.assertEqual(
            sum(e["event"] == "listening_feedback" for e in self.events), 2
        )
        self.feed(SILENCE, 91)  # Total silence has reached 7968 ms.
        self.assertFalse(self.worker.capture.done)
        attention = [e for e in self.events if e["event"] == "listening_feedback"]
        self.assertEqual(len(attention), 3)
        self.assertFalse(any(e["event"] == "waiting_beep" for e in self.events))
        self.feed(SILENCE, 1)
        self.assertTrue(self.api.streams[0].finished)
        self.assertEqual(self.worker.capture.reason, "hesitation")
        self.assertEqual(len(self.api.streams), 1)

    def test_resuming_speech_renews_pause_and_completed_question_finishes_quickly(
        self,
    ) -> None:
        """Given a recognizer listening for the end of a turn,
        When speech resumes during a thinking pause,
        Then the pause timer renews and a completed question can finish promptly.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L106-L115
        """
        self.feed(VOICE, 20)
        self.partial("Uma dúvida em")
        self.feed(SILENCE, 180)
        self.feed(VOICE, 20)
        self.partial("Uma dúvida em relação ao tempo de espera: como funciona?")
        self.assertEqual(self.worker.capture.silence_ms, 0)
        self.feed(SILENCE, 20)
        self.assertTrue(self.worker.capture.done)
        self.assertEqual(self.worker.capture.reason, "semantic")

    def test_incomplete_prosody_also_grants_time_without_a_keyword(self) -> None:
        """Given a recognizer listening for the end of a turn,
        When prosody is incomplete without a hesitation keyword,
        Then the speaker receives additional time.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L117-L125
        """
        self.worker.turn_detector.probability = 0.1
        self.feed(VOICE, 20)
        self.partial("Eu estava pensando naquela viagem")
        self.feed(SILENCE, 100)
        self.assertFalse(self.worker.capture.done)
        self.assertTrue(any(e["event"] == "listening_feedback" for e in self.events))
        self.feed(SILENCE, 150)
        self.assertEqual(self.worker.capture.reason, "hesitation")

    def test_first_partial_can_arrive_after_the_normal_silence_limit(self) -> None:
        """Given a recognizer listening for the end of a turn,
        When no partial text has arrived at the ordinary silence endpoint,
        Then the first partial can still be accepted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L127-L133
        """
        self.feed(VOICE, 20)
        self.feed(SILENCE, 85)
        self.assertFalse(self.worker.capture.done)
        self.partial("Uma dúvida em")
        self.feed(SILENCE, 50)
        self.assertFalse(self.worker.capture.done)

    def test_no_voice_does_not_trigger_attention_or_open_stt(self) -> None:
        """Given a recognizer listening for the end of a turn,
        When no speech is detected,
        Then no STT stream or attention prompt starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L135-L139
        """
        self.feed(SILENCE, 157)
        self.assertFalse(self.api.streams)
        self.assertFalse(any(e["event"] == "listening_feedback" for e in self.events))
        self.assertFalse(self.worker.busy)

    def test_model_failure_keeps_text_based_hesitation_window(self) -> None:
        """Given a recognizer listening for the end of a turn,
        When the turn model fails while text suggests hesitation,
        Then the text-based extension remains available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L141-L148
        """
        self.worker.turn_detector = None
        self.feed(VOICE, 20)
        self.partial("Tenho uma dúvida em")
        self.feed(SILENCE, 249)
        self.assertFalse(self.worker.capture.done)
        self.feed(SILENCE, 1)
        self.assertEqual(self.worker.capture.reason, "hesitation")

    def test_thinking_pause_is_not_mistaken_for_a_network_stall(self) -> None:
        """Given a recognizer listening for the end of a turn,
        When the user pauses to think,
        Then the recognizer does not report a stalled provider.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L150-L158
        """
        self.feed(VOICE, 20)
        self.partial("uma dúvida em")
        self.feed(VOICE, 125)
        self.feed(
            SILENCE, 225
        )  # No new words for 11.2 seconds, with only 7.2 seconds of silence.
        self.assertFalse(self.worker.capture.done)
        self.assertFalse(any(e.get("phase") == "error" for e in self.events))
        self.feed(SILENCE, 25)
        self.assertEqual(self.worker.capture.reason, "hesitation")
