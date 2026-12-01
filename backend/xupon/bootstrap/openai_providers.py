"""Bind OpenAI capabilities independently to the configured worker lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from xupon.bootstrap.provider_settings import ProviderSettings
from xupon.conversation.ports import BatchReplyGenerator, ReplyGenerator
from xupon.voice_interaction.speech_input.ports import SpeechRecognizer

if TYPE_CHECKING:
    from xupon.bootstrap.providers import ReplyOptions
    from xupon.adapters.tts.openai.voice import OpenAIVoice
    from xupon.adapters.tts.openai.realtime import OpenAIRealtimeVoice


def recognizer(
    settings: ProviderSettings, project: str | None, streaming: bool
) -> SpeechRecognizer:
    """Send a completed utterance in the configured speech language."""
    from xupon.adapters.stt.openai.recognizer import OpenAISpeech
    from xupon.bootstrap.regional import regional

    return OpenAISpeech(
        regional().speech_code, model=settings.openai_stt_model, smart_turn=streaming
    )


def voice(settings: ProviderSettings) -> OpenAIVoice | OpenAIRealtimeVoice:
    """Construct the same voice for streaming PCM and batch WAV output."""
    from xupon.adapters.tts.openai.voice import OpenAIVoice

    if settings.openai_tts_model.startswith("gpt-realtime"):
        from xupon.adapters.tts.openai.realtime import OpenAIRealtimeVoice

        return OpenAIRealtimeVoice(settings.openai_tts_model, settings.openai_voice)
    return OpenAIVoice(settings.openai_tts_model, settings.openai_voice)


def streaming_replies(options: ReplyOptions) -> ReplyGenerator:
    """Compose the OpenAI writer with the independently selected intent router."""
    from xupon.bootstrap.routed_replies import openai_writer, routed_replies

    return routed_replies(options, openai_writer)


def batch_replies(options: ReplyOptions) -> BatchReplyGenerator:
    """Collect the routed reply for legacy playback."""
    from xupon.conversation.routing.batch import BatchRoutedAnswers
    from xupon.bootstrap.routed_replies import openai_writer, routed_replies

    return BatchRoutedAnswers(routed_replies(options, openai_writer))
