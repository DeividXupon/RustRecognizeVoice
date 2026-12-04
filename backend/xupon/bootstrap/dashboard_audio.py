"""Serve local audio cues with provider selection and sanitized failure diagnostics."""

import json
from urllib.parse import parse_qsl

import httpx

from xupon.bootstrap.cue_voice import VOICE_PROVIDERS, library_for, synthesize_cue
from xupon.bootstrap.provider_settings import ProviderSettings
from xupon.bootstrap.regional import regional
from xupon.features.dashboard import audio_cues, audio_profiles
from xupon.features.dashboard.settings import InputError
from xupon.storage.configuration import profile
from xupon.storage.database import Database
from xupon.storage.provider_details import (
    ProviderDetails,
    ProviderFailure,
    record_failure,
)
from xupon.storage.telemetry import insert_log
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.cue_profiles import (
    BUNDLED,
    active_id,
    profiles,
    settings_for,
)


def handle(
    database: Database, route: str, body: dict[str, object]
) -> dict[str, object]:
    """Select a registered preview voice and delegate cue lookup or generation."""
    regional.cache_clear()
    settings = ProviderSettings.load()
    provider: object
    if route == "audio_cues":
        query = body.get("query", "")
        if not isinstance(query, str) or len(query) > 256:
            raise InputError("invalid_filter")
        provider = dict(parse_qsl(query, max_num_fields=2)).get(
            "provider", settings.tts
        )
    else:
        provider = body.get("provider", settings.tts)
    if not isinstance(provider, str) or provider not in VOICE_PROVIDERS:
        raise InputError("audio_cue_provider")
    revision = (
        audio_profiles.change(database, body) if route == "change_audio_cues" else None
    )
    values = profile("audio_cues") or {}
    entries = profiles(values)
    active = active_id(values, entries)
    if route in ("audio_cues", "change_audio_cues"):
        library = library_for(
            provider, settings, active, settings_for(entries.get(active))
        )
        return {
            "provider": provider,
            "primary": settings.tts,
            "providers": VOICE_PROVIDERS,
            "profile": active,
            "profiles": [
                {"id": ident, "name": entry["name"], "built_in": ident == BUNDLED}
                for ident, entry in entries.items()
            ],
            "cues": audio_cues.read(library),
            "revision": revision,
        }
    ident = body.get("profile", active)
    if not isinstance(ident, str) or ident not in entries:
        raise InputError("audio_cue_profile_missing")
    library = library_for(provider, settings, ident, settings_for(entries[ident]))
    try:
        return audio_cues.play(
            library, body.get("id"), lambda script: synthesize_cue(provider, script)
        )
    except (
        VoiceError,
        ProviderFailure,
        httpx.HTTPError,
        OSError,
        RuntimeError,
    ) as error:
        details: ProviderDetails = {"operation": "audio_cue_preview"}
        record_failure(details, error)
        with database.transaction() as conn:
            insert_log(
                conn,
                None,
                None,
                provider,
                "error",
                "audio_cue_generation_failed",
                json.dumps(details),
            )
        raise InputError("audio_cue_generation_failed") from None
