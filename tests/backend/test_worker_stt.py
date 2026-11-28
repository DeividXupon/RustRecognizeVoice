"""Regressões da escolha de STT nos dois fluxos, sem áudio ou chamadas externas."""

from contextlib import ExitStack, contextmanager
import asyncio
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, patch

import xupon.bootstrap.worker as worker
from test_transcription import FakeApi, SILENCE, VOICE, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber


class ScribeInitialTextTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.api.initial_text_timeout_s = 5.0
        self.now = 0.0
        self.events = []
        self.transcriber = CommandTranscriber(
            self.api,
            lambda event, **fields: self.events.append({"event": event, **fields}),
            capture, clock=lambda: self.now,
        )
        self.addCleanup(self.transcriber.close)
        self.transcriber.start(1, 0)
        self.transcriber.feed(1, VOICE * 6)
        self.stream = self.api.streams[0]
        self.stream.callback({"kind": "streaming"})
        self.transcriber.poll()

    def test_waits_for_initial_scribe_buffer_then_uses_two_seconds_after_text(self):
        self.now = 2.1
        self.transcriber.feed(2, VOICE * 10)
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.assertFalse(self.stream.finished)
        self.now = 2.5
        self.stream.callback({"kind": "partial", "text": "Acenda a luz"})
        self.transcriber.poll()
        self.now = 3.5
        self.stream.callback({"kind": "partial", "text": "Acenda a luz"})
        self.transcriber.poll()  # Texto repetido não renova a janela.
        self.now = 4.499
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.now = 4.5
        self.transcriber.poll()
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "words")
        self.assertTrue(self.stream.finished)

    def test_initial_text_window_remains_bounded_and_beeps_at_its_half(self):
        self.now = 1.0
        self.transcriber.poll()
        self.assertFalse(any(event["event"] == "waiting_beep" for event in self.events))
        self.now = 2.5
        self.transcriber.poll()
        beeps = [event for event in self.events if event["event"] == "waiting_beep"]
        self.assertEqual(len(beeps), 1)
        self.assertEqual(beeps[0]["reason"], "Sem texto novo · 2500ms")
        self.now = 4.999
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.now = 5.0
        self.transcriber.poll()
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "words")
        self.assertTrue(self.stream.finished)

    def test_initial_scribe_buffer_does_not_extend_local_silence_endpoint(self):
        self.transcriber.feed(2, SILENCE * 32)
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "silence")
        self.assertTrue(self.stream.finished)


class ImmediateThread:
    """Consome o stdin finito antes do loop, sem disputa com uma thread real."""

    def __init__(self, target, args=(), **_kwargs):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class WorkerSpeechTests(unittest.TestCase):
    @contextmanager
    def environment(self, mode, **overrides):
        args = SimpleNamespace(
            model=Path("models/xupon.onnx"), pipeline=mode,
            threshold=.999622, confirm_frames=1, cooldown_ms=2000,
            playback_backend="auto", device=None, denoise=False, raw_audio=False,
            no_transcription=False, no_answer=False, no_voice=False,
            cloud_project="xupon-gemini-project",
        )
        for name, value in overrides.items():
            setattr(args, name, value)
        events = []
        speech = SimpleNamespace(provider="ElevenLabs", model="scribe_v3_live", close=Mock())
        research = SimpleNamespace(close=Mock(), aclose=AsyncMock())
        play_tv = SimpleNamespace(close=Mock(), aclose=AsyncMock())
        host = MagicMock()
        host.name = "Microfone de teste"
        host.output_name = "Saída de teste"
        host.sample_rate = 16_000
        host.generation = 0
        host.waiting = False
        host.supports_barge_in = True
        host.__enter__.return_value = host
        # Falha imediatamente se o shutdown deixar de ser consumido.
        host.read.side_effect = AssertionError("O loop deveria encerrar antes de ler áudio")
        mic = Mock(name="microphone", sample_rate=16_000, generation=0, waiting=False)
        mic.read.side_effect = host.read.side_effect
        conversation = MagicMock()
        conversation.transcriber.turn_detector_issue = ""
        notification = Mock()
        notification.poll_error.return_value = None
        notification.poll_played.return_value = None
        with ExitStack() as stack:
            def mocked(target, **kwargs):
                return stack.enter_context(patch(target, **kwargs))

            mocked("xupon.bootstrap.protocol.sys.stdin", new=StringIO('{"command":"shutdown"}\n'))
            mocked("xupon.bootstrap.protocol.threading.Thread", new=ImmediateThread)
            mocked("xupon.features.reminders.scheduler.ReminderWorker")
            mocked("xupon.bootstrap.worker.emit", side_effect=lambda event, **fields: events.append({"event": event, **fields}))
            mocked("xupon.bootstrap.worker.load_model", return_value=(None, "Modelo desativado no teste"))
            mocked("xupon.bootstrap.worker.AudioFrames")
            legacy_context = mocked("xupon.bootstrap.worker.LegacyConversationMemory")
            research_start = mocked("xupon.bootstrap.worker.start_research", return_value=research, create=True)
            play_start = mocked("xupon.bootstrap.worker.start_play_tv", return_value=play_tv)
            mocked("xupon.adapters.audio.windows_host.client.AudioHost", return_value=host)
            mocked("xupon.adapters.audio.portaudio.microphone.Microphone", return_value=mic)
            mocked("xupon.voice_interaction.speech_output.chime.NotificationSound", return_value=notification)
            mocked("xupon.voice_interaction.turns.pipeline.Conversation", return_value=conversation)
            mocked("xupon.voice_interaction.turns.pipeline.load_config", return_value={})
            mocked("xupon.conversation.memory.from_config")
            mocked("xupon.voice_interaction.speech_input.transcription.CommandTranscriber")
            old_speech = mocked("xupon.adapters.stt.google.recognizer.GoogleSpeech", side_effect=AssertionError("STT antigo foi usado"))
            resolve = mocked("xupon.adapters.auth.google.project.resolve_project", side_effect=AssertionError("Não deveria resolver projeto Google"))
            gcloud = mocked("xupon.adapters.stt.google.recognizer.gcloud", side_effect=AssertionError("Não deveria executar gcloud"))
            new_speech = mocked("xupon.adapters.stt.elevenlabs.recognizer.ElevenSpeech", return_value=speech)
            speaker = mocked("xupon.adapters.speaker_identification.elevenlabs.identifier.SpeakerIdentifier")
            mocked("xupon.features.people.identification.SpeakerWorker")
            stream_answers = mocked("xupon.bootstrap.providers.streaming_gemini")
            stream_answers.return_value.project = args.cloud_project
            legacy_answers = mocked("xupon.bootstrap.providers.batch_gemini")
            legacy_answers.return_value.project = args.cloud_project
            answer_worker = mocked("xupon.conversation.legacy.AnswerWorker")
            stream_voice = mocked("xupon.adapters.tts.elevenlabs.streaming.ElevenStreamingVoice")
            legacy_voice = mocked("xupon.adapters.tts.elevenlabs.voice.ElevenLabsVoice")
            legacy_voice_worker = mocked("xupon.voice_interaction.speech_output.legacy.VoiceWorker")
            mocked("xupon.voice_interaction.speech_output.waiting_audio.load_bank", return_value=None)
            yield SimpleNamespace(
                args=args, events=events, speech=speech, host=host, mic=mic,
                new_speech=new_speech, old_speech=old_speech, speaker=speaker,
                stream_answers=stream_answers, legacy_answers=legacy_answers,
                stream_voice=stream_voice, legacy_voice=legacy_voice,
                resolve=resolve, gcloud=gcloud, conversation=conversation,
                research=research, research_start=research_start, answer_worker=answer_worker,
                play_tv=play_tv, play_start=play_start,
                legacy_voice_worker=legacy_voice_worker, legacy_context=legacy_context,
            )

    def test_transcription_only_does_not_require_google_project_or_voice(self):
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), self.environment(mode, no_answer=True, cloud_project=None) as env:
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
                ready = next(event for event in env.events if event["event"] == "speech_ready")
                self.assertEqual(ready["provider"], "ElevenLabs")
                self.assertEqual(ready["model"], "scribe_v3_live")
                self.assertIsNone(ready["project"])
                self.assertIsNone(ready["issue"])
                self.assertEqual(env.events[-1]["event"], "stopped")

    def test_local_wake_only_does_not_initialize_any_cloud_client(self):
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), self.environment(mode, no_transcription=True) as env:
                worker.listen(env.args)
                for client in (env.new_speech, env.old_speech, env.speaker,
                               env.stream_answers, env.legacy_answers,
                               env.stream_voice, env.legacy_voice,
                               env.resolve, env.gcloud, env.research_start, env.play_start):
                    client.assert_not_called()
                self.assertFalse(any(event["event"] == "speech_ready" for event in env.events))
                self.assertEqual(env.events[-1]["event"], "stopped")

    def test_disabling_voice_preserves_eleven_transcription_and_gemini_answers(self):
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), self.environment(mode, no_voice=True) as env:
                worker.listen(env.args)
                env.new_speech.assert_called_once()
                env.old_speech.assert_not_called()
                answer_client = env.stream_answers if mode == "streaming" else env.legacy_answers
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
                ready = next(event for event in env.events if event["event"] == "speech_ready")
                self.assertEqual(ready["provider"], "ElevenLabs")
                self.assertEqual(ready["project"], env.args.cloud_project)
                self.assertIsNone(ready["issue"])

    def test_full_pipeline_keeps_eleven_voice_and_speaker_identification(self):
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), self.environment(mode) as env:
                worker.listen(env.args)
                env.new_speech.assert_called_once()
                env.speaker.assert_called_once()
                env.research_start.assert_called_once_with()
                answer_client = env.stream_answers if mode == "streaming" else env.legacy_answers
                self.assertIs(answer_client.call_args.args[0].research, env.research)
                voice_client = env.stream_voice if mode == "streaming" else env.legacy_voice
                voice_client.assert_called_once()
                if mode == "streaming":
                    env.conversation.close.assert_called_once()
                else:
                    env.speech.close.assert_called_once()
                    env.answer_worker.return_value.close.assert_called_once()
                env.research.close.assert_called_once()
                env.host.read.assert_not_called()
                env.mic.read.assert_not_called()

    def test_legacy_provider_failure_keeps_local_wake_but_never_starts_cloud_capture(self):
        import numpy as np

        with self.environment("legacy") as env, ExitStack() as patches:
            env.legacy_voice.side_effect = RuntimeError("TTS credentials unavailable")
            pcm = np.zeros(1280, dtype=np.int16)
            patches.enter_context(patch.object(worker, "load_model", return_value=(Mock(), None)))
            patches.enter_context(patch.object(worker, "predict_frame", return_value=(-12., 1.0)))
            patches.enter_context(patch.object(worker.AudioFrames.return_value, "push", return_value=[pcm]))
            from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
            transcriber = CommandTranscriber.return_value
            transcriber.busy = False

            def on_ready(commands, calendar, ntfy):
                def read():
                    commands.put({"command": "shutdown"})
                    return pcm
                env.mic.read.side_effect = read

            patches.enter_context(patch.object(worker, "start_input", side_effect=on_ready))
            worker.listen(env.args)
            self.assertTrue(any(e["event"] == "speech_ready" and e["issue"] for e in env.events))
            self.assertTrue(any(e["event"] == "turn_started" for e in env.events))
            transcriber.start.assert_not_called()
            transcriber.feed.assert_not_called()

    def test_speech_client_is_closed_if_answer_initialization_fails(self):
        for mode in ("streaming", "legacy"):
            with self.subTest(mode=mode), self.environment(mode, no_voice=True) as env:
                answer_client = env.stream_answers if mode == "streaming" else env.legacy_answers
                answer_client.side_effect = RuntimeError("Gemini indisponível no teste")
                if mode == "streaming":
                    with self.assertRaisesRegex(RuntimeError, "Gemini indisponível no teste"):
                        worker.listen(env.args)
                    env.conversation.close.assert_not_called()
                else:
                    worker.listen(env.args)
                    ready = next(event for event in env.events if event["event"] == "speech_ready")
                    self.assertEqual(ready["issue"], "Gemini indisponível no teste")
                env.speech.close.assert_called_once()
                env.research_start.assert_called_once_with()
                env.research.close.assert_called_once()

    def test_streaming_voice_startup_failure_closes_the_routed_reply(self):
        with self.environment("streaming") as env:
            close_reply = AsyncMock()
            env.stream_answers.return_value.aclose = close_reply
            env.stream_voice.side_effect = RuntimeError("TTS unavailable")
            with self.assertRaisesRegex(RuntimeError, "TTS unavailable"):
                worker.listen(env.args)
            env.speech.close.assert_called_once()
            close_reply.assert_awaited_once()
            env.conversation.close.assert_not_called()

    def test_legacy_research_event_reaches_panel_and_waiting_voice_without_becoming_an_answer(self):
        for no_voice in (False, True):
            with self.subTest(no_voice=no_voice), self.environment("legacy", no_voice=no_voice) as env:
                worker.listen(env.args)
                callback = env.answer_worker.call_args.args[1]
                fields = dict(id=7, phase="searching", query="Consulta pública", sources=[])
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


class OptionalResearchTests(unittest.TestCase):
    def test_invalid_research_configuration_does_not_abort_voice_application(self):
        with patch("xupon.adapters.research.opencode.client.OpenCodeResearch", side_effect=RuntimeError("private configuration detail")):
            research = worker.start_research()
        self.assertIsNotNone(research)
        with self.assertRaises(Exception) as failure:
            asyncio.run(research.search("Consulta pública"))
        self.assertNotIn("private configuration detail", str(failure.exception))
        self.assertTrue(str(failure.exception))
        research.close()

    def test_partially_started_research_is_closed_after_start_failure(self):
        backend = Mock(enabled=True)
        backend.start.side_effect = RuntimeError("private backend detail")
        with patch("xupon.adapters.research.opencode.client.OpenCodeResearch", return_value=backend):
            unavailable = worker.start_research()
        backend.close.assert_called_once_with()
        with self.assertRaises(Exception) as result:
            asyncio.run(unavailable.search("example"))
        self.assertNotIn("private backend detail", str(result.exception))

    def test_explicitly_disabled_research_does_not_start_server(self):
        backend = SimpleNamespace(enabled=False, start=Mock(), close=Mock())
        with patch("xupon.adapters.research.opencode.client.OpenCodeResearch", return_value=backend):
            self.assertIsNone(worker.start_research())
        backend.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
