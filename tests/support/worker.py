"""Synthetic fixtures for worker stt scenarios."""

from contextlib import ExitStack, contextmanager
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch


class ImmediateThread:
    """Consume finite stdin before the loop to make command delivery deterministic."""

    def __init__(self, target, args=(), **_kwargs):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


@contextmanager
def worker_environment(mode, **overrides):
    args = SimpleNamespace(
        model=Path("models/xupon.onnx"),
        pipeline=mode,
        threshold=0.999622,
        confirm_frames=1,
        cooldown_ms=2000,
        playback_backend="auto",
        device=None,
        denoise=False,
        raw_audio=False,
        no_transcription=False,
        no_answer=False,
        no_voice=False,
        cloud_project="xupon-gemini-project",
    )
    for name, value in overrides.items():
        setattr(args, name, value)
    owner = (
        "xupon.bootstrap.worker"
        if mode == "legacy"
        else "xupon.bootstrap.streaming_worker"
    )
    events = []
    speech = SimpleNamespace(
        provider="ElevenLabs", model="scribe_v3_live", close=Mock()
    )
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
    # Fail immediately if the shutdown command is never consumed.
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

        mocked(
            "xupon.bootstrap.protocol.sys.stdin",
            new=StringIO('{"command":"shutdown"}\n'),
        )
        mocked("xupon.bootstrap.protocol.threading.Thread", new=ImmediateThread)
        mocked("xupon.features.reminders.scheduler.ReminderWorker")
        mocked(
            f"{owner}.emit",
            side_effect=lambda event, **fields: events.append(
                {"event": event, **fields}
            ),
        )
        mocked(
            f"{owner}.load_model",
            return_value=(None, "Modelo desativado no teste"),
        )
        mocked(f"{owner}.AudioFrames")
        legacy_context = mocked("xupon.bootstrap.worker.LegacyConversationMemory")
        research_start = mocked(
            f"{owner}.start_research", return_value=research, create=True
        )
        play_start = mocked(f"{owner}.start_play_tv", return_value=play_tv)
        mocked("xupon.adapters.audio.windows_host.client.AudioHost", return_value=host)
        mocked("xupon.adapters.audio.portaudio.microphone.Microphone", return_value=mic)
        mocked(
            "xupon.voice_interaction.speech_output.chime.NotificationSound",
            return_value=notification,
        )
        mocked(
            "xupon.voice_interaction.turns.pipeline.Conversation",
            return_value=conversation,
        )
        mocked("xupon.voice_interaction.turns.pipeline.load_config", return_value={})
        mocked("xupon.conversation.memory.from_config")
        mocked("xupon.voice_interaction.speech_input.transcription.CommandTranscriber")
        old_speech = mocked(
            "xupon.adapters.stt.google.recognizer.GoogleSpeech",
            side_effect=AssertionError("STT antigo foi usado"),
        )
        resolve = mocked(
            "xupon.adapters.auth.google.project.resolve_project",
            side_effect=AssertionError("Não deveria resolver projeto Google"),
        )
        gcloud = mocked(
            "xupon.adapters.stt.google.recognizer.gcloud",
            side_effect=AssertionError("Não deveria executar gcloud"),
        )
        new_speech = mocked(
            "xupon.adapters.stt.elevenlabs.recognizer.ElevenSpeech", return_value=speech
        )
        speaker = mocked(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.SpeakerIdentifier"
        )
        mocked("xupon.features.people.identification.SpeakerWorker")
        stream_answers = mocked("xupon.bootstrap.providers.streaming_gemini")
        stream_answers.return_value.project = args.cloud_project
        legacy_answers = mocked("xupon.bootstrap.providers.batch_gemini")
        legacy_answers.return_value.project = args.cloud_project
        answer_worker = mocked("xupon.conversation.legacy.AnswerWorker")
        stream_voice = mocked(
            "xupon.adapters.tts.elevenlabs.streaming.ElevenStreamingVoice"
        )
        legacy_voice = mocked("xupon.adapters.tts.elevenlabs.voice.ElevenLabsVoice")
        legacy_voice_worker = mocked(
            "xupon.voice_interaction.speech_output.legacy.VoiceWorker"
        )
        mocked(
            "xupon.voice_interaction.speech_output.waiting_audio.load_bank",
            return_value=None,
        )
        yield SimpleNamespace(
            args=args,
            events=events,
            speech=speech,
            host=host,
            mic=mic,
            new_speech=new_speech,
            old_speech=old_speech,
            speaker=speaker,
            stream_answers=stream_answers,
            legacy_answers=legacy_answers,
            stream_voice=stream_voice,
            legacy_voice=legacy_voice,
            resolve=resolve,
            gcloud=gcloud,
            conversation=conversation,
            research=research,
            research_start=research_start,
            answer_worker=answer_worker,
            play_tv=play_tv,
            play_start=play_start,
            legacy_voice_worker=legacy_voice_worker,
            legacy_context=legacy_context,
        )
