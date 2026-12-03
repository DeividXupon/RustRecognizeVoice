"""Select each cloud capability independently. Factories only open enabled capabilities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from xupon.conversation.tools import Calendar, Forecast, Research
from xupon.bootstrap.voice_services import LocalVoiceService
from xupon.bootstrap.provider_settings import ProviderSettings as ProviderSettings

if TYPE_CHECKING:
    from xupon.adapters.tts.piper.voice import PiperVoice
    from xupon.features.people.identification import SpeakerRecognizer
    from xupon.features.people.workflow import PeopleWorkflow

import os
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generic, Literal, Protocol, TypeVar, overload, runtime_checkable

from xupon.conversation.ports import BatchReplyGenerator, ReplyGenerator
from xupon.voice_interaction.events import EventPublisher
from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.speech_input.ports import SpeechRecognizer
from xupon.voice_interaction.speech_output.ports import (
    BatchSpeechSynthesizer,
    SpeechSynthesizer,
)
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


@dataclass(frozen=True)
class ReplyOptions:
    """Dependencies and feature flags passed to whichever reply generator is selected."""

    project: str | None
    voice_enabled: bool
    research: Research | None
    weather: Forecast | None
    calendar: Calendar | None
    people: PeopleWorkflow | None
    settings: ProviderSettings | None = None


RecognizerFactory = Callable[[str | None, bool], SpeechRecognizer]
Stream = TypeVar("Stream")
Batch = TypeVar("Batch")


@dataclass(frozen=True)
class Modes(Generic[Stream, Batch]):
    """Pair batch and streaming factories for a single provider registration."""

    streaming: Stream
    batch: Batch


ReplyFactory = Modes[
    Callable[[ReplyOptions], ReplyGenerator],
    Callable[[ReplyOptions], BatchReplyGenerator],
]
SynthesizerFactory = Modes[
    Callable[[], SpeechSynthesizer], Callable[[], BatchSpeechSynthesizer]
]
Factory = TypeVar("Factory")


def eleven_recognizer(project: str | None, streaming: bool) -> SpeechRecognizer:
    """Create the ElevenLabs recognizer with endpointing appropriate for the selected mode."""
    from xupon.adapters.stt.elevenlabs.recognizer import ElevenSpeech

    return ElevenSpeech(smart_turn=True) if streaming else ElevenSpeech()


def eleven_speaker_identifier() -> SpeakerRecognizer:
    """Load the enrollment-aware identifier only when this provider is selected."""
    from xupon.adapters.speaker_identification.elevenlabs.identifier import (
        SpeakerIdentifier,
    )

    return SpeakerIdentifier()


def sherpa_speaker_identifier() -> SpeakerRecognizer:
    """Bind local speaker matching to the installation's approved recordings."""
    from xupon.adapters.speaker_identification.sherpa_onnx.identifier import (
        SherpaSpeakerIdentifier,
    )
    from xupon.adapters.speaker_identification.sherpa_onnx.model import MODEL_DIR
    from xupon.features.people.sqlite_store import installed_people

    def recordings() -> dict[str, tuple[Path, ...]]:
        """Read only the current installation's enrollment references when needed."""
        return installed_people().speaker_recordings()

    return SherpaSpeakerIdentifier(
        Path(os.getenv("XUPON_ROOT", ".")) / MODEL_DIR, recordings
    )


def speaker_factories() -> dict[str, Callable[[], SpeakerRecognizer | None]]:
    """Provide lazy defaults for both configured and programmatically constructed registries."""
    return {
        "elevenlabs": eleven_speaker_identifier,
        "sherpa_onnx": sherpa_speaker_identifier,
        "none": lambda: None,
    }


def google_recognizer(project: str | None, streaming: bool) -> SpeechRecognizer:
    """Create Google Speech with the selected project and endpointing mode."""
    from xupon.adapters.stt.google.recognizer import GoogleSpeech

    return GoogleSpeech(project, smart_turn=streaming)


def groq_recognizer(_project: str | None, streaming: bool) -> SpeechRecognizer:
    """Send completed utterances to Groq in the configured speech language."""
    from xupon.adapters.stt.groq.recognizer import GroqSpeech
    from xupon.bootstrap.regional import regional

    return GroqSpeech(regional().speech_code, smart_turn=streaming)


def unclose_recognizer(_project: str | None, streaming: bool) -> SpeechRecognizer:
    """Prepare Parakeet V3 inside the voice worker when selected."""
    from xupon.adapters.stt.uncloseai.model import MODEL_DIR, Parakeet
    from xupon.adapters.stt.uncloseai.recognizer import UncloseSpeech

    model = Parakeet(Path(os.getenv("XUPON_ROOT", ".")) / MODEL_DIR)
    return UncloseSpeech(model.transcribe, smart_turn=streaming)


def streaming_gemini(options: ReplyOptions) -> ReplyGenerator:
    """Construct the streaming reply implementation from the configured tool services."""
    from xupon.bootstrap.routed_replies import gemini_writer, routed_replies

    return routed_replies(options, gemini_writer)


def batch_gemini(options: ReplyOptions) -> BatchReplyGenerator:
    """Construct the batch reply implementation from the same feature options."""
    from xupon.bootstrap.routed_replies import gemini_writer, routed_replies
    from xupon.conversation.routing.batch import BatchRoutedAnswers

    return BatchRoutedAnswers(routed_replies(options, gemini_writer))


def streaming_kilo(options: ReplyOptions) -> ReplyGenerator:
    """Compose the Kilo Gateway writer for a streaming voice session."""
    from xupon.bootstrap.routed_replies import kilo_writer, routed_replies

    return routed_replies(options, kilo_writer)


def batch_kilo(options: ReplyOptions) -> BatchReplyGenerator:
    """Collect the Kilo Gateway stream for a legacy voice session."""
    from xupon.bootstrap.routed_replies import kilo_writer, routed_replies
    from xupon.conversation.routing.batch import BatchRoutedAnswers

    return BatchRoutedAnswers(routed_replies(options, kilo_writer))


def streaming_claude(options: ReplyOptions) -> ReplyGenerator:
    """Compose the configured Claude writer for a streaming voice session."""
    from xupon.bootstrap.routed_replies import claude_writer, routed_replies

    return routed_replies(options, claude_writer)


def batch_claude(options: ReplyOptions) -> BatchReplyGenerator:
    """Collect a routed Claude stream for batch playback."""
    from xupon.bootstrap.routed_replies import claude_writer, routed_replies
    from xupon.conversation.routing.batch import BatchRoutedAnswers

    return BatchRoutedAnswers(routed_replies(options, claude_writer))


def streaming_eleven() -> SpeechSynthesizer:
    """Create the incremental ElevenLabs synthesis adapter."""
    from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice

    return ElevenStreamingVoice()


def batch_eleven() -> BatchSpeechSynthesizer:
    """Create the WAV-producing ElevenLabs synthesis adapter."""
    from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice

    return ElevenLabsVoice()


def piper_voice() -> PiperVoice:
    """Create the loopback Piper adapter shared by both synthesis modes."""
    from xupon.adapters.tts.piper.voice import PiperVoice

    return PiperVoice()


def selected(registry: Mapping[str, Factory], name: str, capability: str) -> Factory:
    """Resolve a registered factory and report unsupported provider names before opening resources."""
    try:
        return registry[name]
    except KeyError:
        raise ValueError(
            f"Unknown {capability} provider {name!r}. Available: {', '.join(sorted(registry))}"
        ) from None


@dataclass(frozen=True)
class Providers:
    """Wire capability names to factories without coupling feature code to provider SDKs."""

    settings: ProviderSettings
    recognizers: Mapping[str, RecognizerFactory]
    replies: Mapping[str, ReplyFactory]
    voices: Mapping[str, SynthesizerFactory]
    identifiers: Mapping[str, Callable[[], SpeakerRecognizer | None]] = field(
        default_factory=speaker_factories
    )

    @classmethod
    def from_config(cls) -> "Providers":
        """Resolve installed provider registrations for this household."""
        from functools import partial
        from xupon.bootstrap import openai_providers

        settings = ProviderSettings.load()
        openai_voice = partial(openai_providers.voice, settings)
        return cls(
            settings,
            {
                "elevenlabs": eleven_recognizer,
                "google": google_recognizer,
                "openai": partial(openai_providers.recognizer, settings),
                "groq": groq_recognizer,
                "uncloseai": unclose_recognizer,
            },
            {
                "gemini": Modes(streaming_gemini, batch_gemini),
                "claude": Modes(streaming_claude, batch_claude),
                "kilo": Modes(streaming_kilo, batch_kilo),
                "openai": Modes(
                    openai_providers.streaming_replies, openai_providers.batch_replies
                ),
            },
            {
                "elevenlabs": Modes(streaming_eleven, batch_eleven),
                "piper": Modes(piper_voice, piper_voice),
                "openai": Modes(openai_voice, openai_voice),
            },
        )

    def speaker_identifier(self) -> SpeakerRecognizer | None:
        """Build the selected identity provider, or omit identity processing when disabled."""
        primary = self.settings.speaker_identification
        names = self.settings.chain("speaker_identification", primary)
        if primary != "none" and len(names) > 1:
            from xupon.features.people.cascade import SpeakerCascade

            return SpeakerCascade(
                {
                    name: selected(self.identifiers, name, "speaker identification")
                    for name in names
                },
                "speaker",
            )
        factory = selected(
            self.identifiers,
            self.settings.speaker_identification,
            "speaker identification",
        )
        return factory()

    def recognizer(
        self,
        *,
        project: str | None,
        streaming: bool,
        emit: EventPublisher | None = None,
    ) -> SpeechRecognizer:
        """Build the selected recognizer for the requested worker mode."""
        names = self.settings.chain("stt", self.settings.stt)
        if len(names) > 1:
            from functools import partial
            from xupon.voice_interaction.speech_input.cascade import RecognitionCascade

            return RecognitionCascade(
                {
                    name: partial(
                        selected(self.recognizers, name, "STT"), project, streaming
                    )
                    for name in names
                },
                streaming,
            )
        factory = selected(self.recognizers, self.settings.stt, "STT")
        if emit is not None and self.settings.stt == "uncloseai":
            emit("notice", message=localized("stt.uncloseai_preparing"), error=False)
        return factory(project, streaming)

    @overload
    def reply_generator(
        self,
        *,
        project: str | None,
        streaming: Literal[True],
        voice_enabled: bool,
        research: Research | None = None,
        weather: Forecast | None = None,
        calendar: Calendar | None = None,
    ) -> ReplyGenerator: ...

    @overload
    def reply_generator(
        self,
        *,
        project: str | None,
        streaming: Literal[False],
        voice_enabled: bool,
        research: Research | None = None,
        weather: Forecast | None = None,
        calendar: Calendar | None = None,
    ) -> BatchReplyGenerator: ...

    def reply_generator(
        self,
        *,
        project: str | None,
        streaming: bool,
        voice_enabled: bool,
        research: Research | None = None,
        weather: Forecast | None = None,
        calendar: Calendar | None = None,
    ) -> ReplyGenerator | BatchReplyGenerator:
        """Return the selected streaming or batch writer with the tool services supplied by bootstrap."""
        factory = selected(self.replies, self.settings.llm, "LLM")
        from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
        from xupon.bootstrap.calendar import calendar_service
        from xupon.bootstrap.reminders import people_workflow

        tools = ReplyOptions(
            project,
            voice_enabled,
            research,
            weather if weather is not None else OpenMeteo(),
            calendar if calendar is not None else calendar_service(),
            people_workflow(),
            self.settings,
        )
        return factory.streaming(tools) if streaming else factory.batch(tools)

    @overload
    def synthesizer(
        self,
        *,
        streaming: Literal[True],
        lifecycle: ExitStack | None = None,
        emit: EventPublisher | None = None,
    ) -> SpeechSynthesizer: ...
    @overload
    def synthesizer(
        self,
        *,
        streaming: Literal[False],
        lifecycle: ExitStack | None = None,
        emit: EventPublisher | None = None,
    ) -> BatchSpeechSynthesizer: ...

    def synthesizer(
        self,
        *,
        streaming: bool,
        lifecycle: ExitStack | None = None,
        emit: EventPublisher | None = None,
    ) -> SpeechSynthesizer | BatchSpeechSynthesizer:
        """Build synthesis and bind any owned local service to the worker lifecycle."""
        names = self.settings.chain("tts", self.settings.tts)
        service = (
            LocalVoiceService(lifecycle)
            if lifecycle is not None and "piper" in names
            else None
        )
        if len(names) > 1:
            from functools import partial
            from xupon.voice_interaction.speech_output.cascade import (
                BatchVoiceCascade,
                StreamingVoiceCascade,
            )

            if streaming:
                return StreamingVoiceCascade(
                    {
                        name: partial(
                            self._voice_factory,
                            name,
                            service,
                            selected(self.voices, name, "TTS").streaming,
                        )
                        for name in names
                    },
                    "tts",
                )
            return BatchVoiceCascade(
                {
                    name: partial(
                        self._voice_factory,
                        name,
                        service,
                        selected(self.voices, name, "TTS").batch,
                    )
                    for name in names
                },
                "tts",
            )
        factory = selected(self.voices, self.settings.tts, "TTS")
        if emit is not None and service is not None:
            emit("voice_preparing", message=localized("tts.piper_preparing"))
        try:
            if streaming:
                return self._voice_factory(
                    self.settings.tts, service, factory.streaming
                )
            return self._voice_factory(self.settings.tts, service, factory.batch)
        finally:
            if emit is not None and service is not None:
                emit("voice_preparing", message=None)

    @staticmethod
    def _voice_factory(
        name: str, service: LocalVoiceService | None, build: Callable[[], Factory]
    ) -> Factory:
        """Prepare a managed local voice only when its factory is used."""
        voice = build()
        if service is not None and name == "piper":
            from xupon.adapters.tts.piper.voice import PiperVoice

            if isinstance(voice, PiperVoice):
                voice.port = service.prepare()
        return voice


@runtime_checkable
class HasWaitingBank(Protocol):
    """Optional synthesis capability exposing compatible local waiting clips."""

    def waiting_bank(self) -> WaitingAudioBank | None:
        """Return the verified bank for the current voice, or None if unavailable."""
        ...


def waiting_bank(voice: object) -> WaitingAudioBank | None:
    """Look up optional voice-compatible clips without requiring every synthesizer to provide them."""
    from xupon.voice_interaction.speech_output.cascade import (
        BatchVoiceCascade,
        StreamingVoiceCascade,
    )

    if isinstance(voice, (BatchVoiceCascade, StreamingVoiceCascade)):
        if voice.names[0] != "elevenlabs":
            return None
        from xupon.adapters.tts.elevenlabs.voice import (
            waiting_bank as elevenlabs_waiting_bank,
        )

        return elevenlabs_waiting_bank()
    return voice.waiting_bank() if isinstance(voice, HasWaitingBank) else None
