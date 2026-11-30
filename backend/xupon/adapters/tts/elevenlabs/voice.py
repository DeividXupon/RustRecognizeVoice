"""Prepare configured ElevenLabs requests and validate returned audio before batch playback."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import TypedDict, cast

import requests

from xupon.adapters.auth.elevenlabs.credentials import load_api_key
from xupon.bootstrap.regional import message as localized
from xupon.bootstrap.regional import regional
from xupon.storage.configuration import profile as stored_profile
from xupon.storage.provider_details import ProviderFailure, read_sync_error_response
from xupon.storage.spans import measure
from xupon.voice_interaction.speech_output.audio import MAX_AUDIO_BYTES, validate_wav
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError
from xupon.voice_interaction.speech_output.reactions import (
    prepare_speech,
)
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank

TTS_ENDPOINT = "https://api.elevenlabs.io/v1/text-to-speech/"


class VoiceConfig(TypedDict):
    """Validated synthesis settings used to build requests and fingerprint local clips."""

    provider: str
    voice_id: str
    model: str
    language_code: str
    api_key_file: str
    stability: float
    base_direction: str


def load_voice_config() -> VoiceConfig:
    """Validate voice settings and apply the configured speech locale and environment voice override."""
    try:
        config = stored_profile("tts")
        if config is None:
            config = json.loads(Path("config/tts.json").read_text())
        if os.environ.get("XUPON_TTS_VOICE_ID"):
            config["voice_id"] = os.environ["XUPON_TTS_VOICE_ID"]
        if (
            config["provider"] != "elevenlabs"
            or config["model"] not in ("eleven_v4", "eleven_v3")
            or not isinstance(config["voice_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9]{1,128}", config["voice_id"])
            or not isinstance(config["language_code"], str)
            or not re.fullmatch(r"[a-z]{2}", config["language_code"])
            or not isinstance(config["api_key_file"], str)
            or not config["api_key_file"].strip()
            or type(config["stability"]) not in (int, float)
            or config["stability"] not in (0, 0.5, 1)
            or not isinstance(config["base_direction"], str)
            or not 1 <= len(config["base_direction"]) <= 240
            or any(char in config["base_direction"] for char in "[]\r\n")
        ):
            raise ValueError()
        config["language_code"] = regional().speech_code
        return cast(VoiceConfig, config)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise VoiceError(
            localized("voice.check_the_elevenlabs_settings_in_config")
        ) from error


def elevenlabs_error(status: int) -> str:
    """Map HTTP status to a display-safe synthesis failure."""
    known = (
        400,
        401,
        402,
        403,
        404,
        422,
        429,
    )
    return (
        localized(f"tts.{status}") if status in known else localized("tts.unavailable")
    )


def waiting_bank() -> WaitingAudioBank | None:
    """Load only waiting clips compatible with the current voice configuration."""
    from xupon.voice_interaction.speech_output.waiting_audio import load_bank

    return load_bank(load_voice_config)


class ElevenLabsVoice:
    """Synthesize bounded WAV responses and cache fixed registration prompts by voice and script."""

    waiting_bank = staticmethod(waiting_bank)

    @measure("elevenlabs", "tts")
    def synthesize(self, text: str, cancelled: threading.Event) -> bytes:
        """Render one reply as validated 24 kHz mono PCM WAV. Raise Cancelled if the turn ends early."""
        if cancelled.is_set():
            raise Cancelled()
        config = load_voice_config()
        if not text.strip() or len(text.encode("utf-8")) > 4000:
            raise VoiceError(localized("voice.speech_length_limit_reached_the_text"))
        spoken, speech = prepare_speech(text)
        if not spoken:
            raise VoiceError(localized("voice.there_is_no_text_to_speak"))
        from xupon.features.people.registration import FIXED_PROMPTS

        if text in FIXED_PROMPTS:
            return self._fixed_audio(speech, cancelled, config)
        return self._request(speech, cancelled, config)

    def _fixed_audio(
        self, speech: str, cancelled: threading.Event, config: VoiceConfig
    ) -> bytes:
        """Validate a cache hit or atomically publish a fresh WAV. Cache write failures still allow playback."""
        from xupon.voice_interaction.speech_output.waiting_audio import fingerprint

        directory = Path(".runtime/tts/registration")
        path = directory / (fingerprint(config, speech) + ".wav")
        try:
            return validate_wav(path.read_bytes())
        except (OSError, VoiceError):
            pass
        audio = self._request(speech, cancelled, config)
        if cancelled.is_set():
            raise Cancelled()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
                try:
                    temp.write(audio)
                    temp.flush()
                    os.replace(temp.name, path)
                finally:
                    Path(temp.name).unlink(missing_ok=True)
        except OSError:
            pass  # The newly synthesized audio can still be played when caching fails.
        return audio

    def synthesize_preset(self, script: str, cancelled: threading.Event) -> bytes:
        """Render a locally authored preset with its native stage directions intact."""
        if cancelled.is_set():
            raise Cancelled()
        if not script.strip() or len(script) > 600:
            raise VoiceError(localized("voice.invalid_waiting_audio_script"))
        return self._request(script, cancelled, load_voice_config())

    def _request(
        self, speech: str, cancelled: threading.Event, config: VoiceConfig
    ) -> bytes:
        """Enforce text and byte limits and check cancellation while reading the HTTP response."""
        speech = f"[{config['base_direction']}] {speech}"
        if len(speech) > 5000:
            raise VoiceError(localized("streaming.the_reply_and_its_performance_tags"))
        key = load_api_key(config)
        if cancelled.is_set():
            raise Cancelled()
        try:
            with requests.post(
                TTS_ENDPOINT + config["voice_id"],
                headers={"xi-api-key": key, "Accept": "audio/wav"},
                params={"output_format": "wav_24000"},
                json={
                    "text": speech,
                    "model_id": config["model"],
                    "language_code": config["language_code"],
                    "voice_settings": {"stability": config["stability"]},
                },
                timeout=(5, 40),
                allow_redirects=False,
                stream=True,
            ) as response:
                if cancelled.is_set():
                    raise Cancelled()
                if response.status_code != 200:
                    raise VoiceError(
                        elevenlabs_error(response.status_code)
                    ) from ProviderFailure(
                        {
                            "reason": "http_error",
                            **read_sync_error_response(response, credentials=(key,)),
                        }
                    )
                audio = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if cancelled.is_set():
                        raise Cancelled()
                    if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                        raise VoiceError(
                            localized(
                                "streaming.elevenlabs_audio_exceeded_the_size_limit"
                            )
                        )
                    audio.extend(chunk)
                if cancelled.is_set():
                    raise Cancelled()
                return validate_wav(bytes(audio))
        except requests.Timeout as error:
            raise VoiceError(
                localized("streaming.elevenlabs_timed_out_while_generating_speech")
            ) from error
        except requests.RequestException as error:
            raise VoiceError(
                localized("voice.unable_to_connect_to_elevenlabs_speech")
            ) from error
