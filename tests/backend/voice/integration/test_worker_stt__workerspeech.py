"""Exercise speech provider selection in both worker modes using synthetic inputs."""

from contextlib import ExitStack
import unittest
from unittest.mock import AsyncMock, Mock, patch
import xupon.bootstrap.worker as worker
from tests.support.worker import worker_environment


class WorkerSpeechTests(unittest.TestCase):
    def test_transcription_only_does_not_require_google_project_or_voice(self) -> None:
        """Given a worker starting a configured speech pipeline,
        When only transcription is enabled,
        Then no Google project or voice service is needed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L170-L189
        """
        for mode in ("streaming", "legacy"):
            with (
                self.subTest(mode=mode),
                worker_environment(mode, no_answer=True, cloud_project=None) as env,
            ):
                worker.listen(env.args)
                env.new_speech.assert_called_once()
                env.old_speech.assert_not_called()
                env.stream_answers.assert_not_called()
                env.legacy_answers.assert_not_called()
                env.stream_voice.assert_not_called()
                env.legacy_voice.assert_not_called()
                env.resolve.assert_not_called()
                env.gcloud.assert_not_called()
                env.research_start.assert_not_called()
                env.play_start.assert_not_called()
                ready = next(
                    event for event in env.events if event["event"] == "speech_ready"
                )
                self.assertEqual(ready["provider"], "ElevenLabs")
                self.assertEqual(ready["model"], "scribe_v3_live")
                self.assertIsNone(ready["project"])
                self.assertIsNone(ready["issue"])
                self.assertEqual(env.events[-1]["event"], "stopped")

    def test_local_wake_only_does_not_initialize_any_cloud_client(self) -> None:
        """Given a worker starting a configured speech pipeline,
        When only local wake detection is enabled,
        Then no cloud client is initialized.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L191-L201
        """
        for mode in ("streaming", "legacy"):
            with (
                self.subTest(mode=mode),
                worker_environment(mode, no_transcription=True) as env,
            ):
                worker.listen(env.args)
                for client in (
                    env.new_speech,
                    env.old_speech,
                    env.speaker,
                    env.stream_answers,
                    env.legacy_answers,
                    env.stream_voice,
                    env.legacy_voice,
                    env.resolve,
                    env.gcloud,
                    env.research_start,
                    env.play_start,
                ):
                    client.assert_not_called()
                self.assertFalse(
                    any(event["event"] == "speech_ready" for event in env.events)
                )
                self.assertEqual(env.events[-1]["event"], "stopped")

    def test_disabling_voice_preserves_eleven_transcription_and_gemini_answers(
        self,
    ) -> None:
        """Given a worker starting a configured speech pipeline,
        When voice output is disabled,
        Then ElevenLabs recognition and Gemini text replies remain available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L203-L228
        """
        for mode in ("streaming", "legacy"):
            with (
                self.subTest(mode=mode),
                worker_environment(mode, no_voice=True) as env,
            ):
                worker.listen(env.args)
                env.new_speech.assert_called_once()
                env.old_speech.assert_not_called()
                answer_client = (
                    env.stream_answers if mode == "streaming" else env.legacy_answers
                )
                answer_client.assert_called_once()
                options = answer_client.call_args.args[0]
                self.assertEqual(options.project, env.args.cloud_project)
                self.assertFalse(options.voice_enabled)
                self.assertIs(options.research, env.research)
                self.assertIs(options.play_tv, env.play_tv)
                from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
                from xupon.features.calendar.service import CalendarService

                self.assertIsInstance(options.weather, OpenMeteo)
                self.assertIsInstance(options.calendar, CalendarService)
                env.play_start.assert_called_once()
                env.play_tv.close.assert_called_once()
                env.research_start.assert_called_once_with()
                env.stream_voice.assert_not_called()
                env.legacy_voice.assert_not_called()
                ready = next(
                    event for event in env.events if event["event"] == "speech_ready"
                )
                self.assertEqual(ready["provider"], "ElevenLabs")
                self.assertEqual(ready["project"], env.args.cloud_project)
                self.assertIsNone(ready["issue"])

    def test_full_pipeline_keeps_eleven_voice_and_speaker_identification(self) -> None:
        """Given a worker starting a configured speech pipeline,
        When all capabilities are enabled,
        Then voice and speaker identification are both wired into the turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L230-L248
        """
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), worker_environment(mode) as env:
                worker.listen(env.args)
                env.new_speech.assert_called_once()
                env.speaker.assert_called_once()
                env.research_start.assert_called_once_with()
                answer_client = (
                    env.stream_answers if mode == "streaming" else env.legacy_answers
                )
                self.assertIs(answer_client.call_args.args[0].research, env.research)
                voice_client = (
                    env.stream_voice if mode == "streaming" else env.legacy_voice
                )
                voice_client.assert_called_once()
                if mode == "streaming":
                    env.conversation.close.assert_called_once()
                else:
                    env.speech.close.assert_called_once()
                    env.answer_worker.return_value.close.assert_called_once()
                env.research.close.assert_called_once()
                env.host.read.assert_not_called()
                env.mic.read.assert_not_called()

    def test_legacy_provider_failure_keeps_local_wake_but_never_starts_cloud_capture(
        self,
    ) -> None:
        """Given a worker starting a configured speech pipeline,
        When the legacy provider fails at startup,
        Then local wake still works and cloud capture stays disabled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L250-L274
        """
        import numpy as np

        with worker_environment("legacy") as env, ExitStack() as patches:
            env.legacy_voice.side_effect = RuntimeError("TTS credentials unavailable")
            pcm = np.zeros(1280, dtype=np.int16)
            patches.enter_context(
                patch.object(worker, "load_model", return_value=(Mock(), None))
            )
            patches.enter_context(
                patch.object(worker, "predict_frame", return_value=(-12.0, 1.0))
            )
            patches.enter_context(
                patch.object(
                    worker.AudioFrames.return_value, "push", return_value=[pcm]
                )
            )
            from xupon.voice_interaction.speech_input.transcription import (
                CommandTranscriber,
            )

            transcriber = CommandTranscriber.return_value
            transcriber.busy = False

            def on_ready(commands, calendar, ntfy):
                def read():
                    commands.put({"command": "shutdown"})
                    return pcm

                env.mic.read.side_effect = read

            patches.enter_context(
                patch.object(worker, "start_input", side_effect=on_ready)
            )
            worker.listen(env.args)
            self.assertTrue(
                any(e["event"] == "speech_ready" and e["issue"] for e in env.events)
            )
            self.assertTrue(any(e["event"] == "turn_started" for e in env.events))
            transcriber.start.assert_not_called()
            transcriber.feed.assert_not_called()

    def test_speech_client_is_closed_if_answer_initialization_fails(self) -> None:
        """Given a worker starting a configured speech pipeline,
        When answer initialization fails after speech opens,
        Then the speech client is closed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L276-L291
        """
        for mode in ("streaming", "legacy"):
            with (
                self.subTest(mode=mode),
                worker_environment(mode, no_voice=True) as env,
            ):
                answer_client = (
                    env.stream_answers if mode == "streaming" else env.legacy_answers
                )
                answer_client.side_effect = RuntimeError("Gemini indisponível no teste")
                if mode == "streaming":
                    with self.assertRaisesRegex(
                        RuntimeError, "Gemini indisponível no teste"
                    ):
                        worker.listen(env.args)
                    env.conversation.close.assert_not_called()
                else:
                    worker.listen(env.args)
                    ready = next(
                        event
                        for event in env.events
                        if event["event"] == "speech_ready"
                    )
                    self.assertEqual(ready["issue"], "Gemini indisponível no teste")
                env.speech.close.assert_called_once()
                env.research_start.assert_called_once_with()
                env.research.close.assert_called_once()

    def test_streaming_voice_startup_failure_closes_the_routed_reply(self) -> None:
        """Given a worker starting a configured speech pipeline,
        When streaming voice startup fails after reply initialization,
        Then the routed reply client is closed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L293-L302
        """
        with worker_environment("streaming") as env:
            close_reply = AsyncMock()
            env.stream_answers.return_value.aclose = close_reply
            env.stream_voice.side_effect = RuntimeError("TTS unavailable")
            with self.assertRaisesRegex(RuntimeError, "TTS unavailable"):
                worker.listen(env.args)
            env.speech.close.assert_called_once()
            close_reply.assert_awaited_once()
            env.conversation.close.assert_not_called()

    def test_legacy_research_event_reaches_panel_and_waiting_voice_without_becoming_an_answer(
        self,
    ) -> None:
        """Given a worker starting a configured speech pipeline,
        When legacy research emits a progress event,
        Then the panel and waiting voice receive it separately from the final answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L304-L319
        """
        for no_voice in (False, True):
            with (
                self.subTest(no_voice=no_voice),
                worker_environment("legacy", no_voice=no_voice) as env,
            ):
                worker.listen(env.args)
                callback = env.answer_worker.call_args.args[1]
                fields = dict(
                    id=7, phase="searching", query="Consulta pública", sources=[]
                )
                callback("research", **fields)
                self.assertEqual(env.events[-1], dict(event="research", **fields))
                env.legacy_context.return_value.record.assert_not_called()
                if no_voice:
                    env.legacy_voice_worker.assert_not_called()
                else:
                    voice = env.legacy_voice_worker.return_value
                    voice.note_research.assert_called_once_with(7, "searching")
                    voice.begin.assert_not_called()
                    voice.start.assert_not_called()
