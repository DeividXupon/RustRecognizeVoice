"""Bind feedback cues to the same speech providers and voices as ordinary replies."""

import os
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import replace
from threading import Event

from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config
from xupon.bootstrap.provider_settings import ProviderSettings
from xupon.storage.configuration import profile
from xupon.storage.piper_settings import model_override, voice_selection
from xupon.voice_interaction.speech_output.cue_audio import CueLibrary, spoken_text
from xupon.voice_interaction.speech_output.cue_profiles import (
    active_id,
    profiles,
    settings_for,
)
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.waiting_audio import (
    WaitingAudioBank,
    WaitingSettings,
    fingerprint,
)

VOICE_PROVIDERS = ("elevenlabs", "piper", "openai")


def library_for(
    provider: str, settings: ProviderSettings, ident: str, catalog: WaitingSettings
) -> CueLibrary:
    """Scope saved cues to the effective provider and audio-affecting voice settings."""
    key: dict[str, object] = {"provider": provider}
    eleven: Mapping[str, object] | None = None
    if provider == "elevenlabs":
        try:
            eleven = load_voice_config()
            key["voice"] = fingerprint(eleven, "audio-cues")
        except VoiceError:
            pass
    elif provider == "openai":
        key.update(model=settings.openai_tts_model, voice=settings.openai_voice)
    else:
        key.update(
            voice=voice_selection((profile("tts") or {}).get("piper_voice")),
            port=os.getenv("XUPON_PIPER_PORT", ""),
        )
        if override := model_override():
            path = override.expanduser().resolve()
            key["model"] = str(path)
            if path.is_file():
                key["model_modified_ns"] = path.stat().st_mtime_ns
    return CueLibrary(ident, catalog, key, eleven)


def synthesize_cue(provider: str, script: str) -> bytes:
    """Render a cue using the requested provider's batch transport and owned resources."""
    from xupon.bootstrap.providers import Providers

    registry = Providers.from_config()
    settings = replace(registry.settings, tts=provider, fallbacks={})
    with ExitStack() as lifecycle:
        synth = replace(registry, settings=settings).synthesizer(
            streaming=False, lifecycle=lifecycle
        )
        if isinstance(synth, ElevenLabsVoice):
            return synth.synthesize_preset(script, Event())
        return synth.synthesize(spoken_text(script), Event())


def playback_bank(voice: object, settings: ProviderSettings) -> WaitingAudioBank | None:
    """Load the primary voice's cue bank without making optional audio a startup dependency."""
    from xupon.bootstrap.providers import waiting_bank

    if settings.tts not in VOICE_PROVIDERS:
        return waiting_bank(voice)
    try:
        values = profile("audio_cues") or {}
        entries = profiles(values)
        ident = active_id(values, entries)
        return library_for(
            settings.tts, settings, ident, settings_for(entries.get(ident))
        ).bank(lambda script: synthesize_cue(settings.tts, script))
    except (OSError, ValueError, KeyError, TypeError, VoiceError):
        return None
