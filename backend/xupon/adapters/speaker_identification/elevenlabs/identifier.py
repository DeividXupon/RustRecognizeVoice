"""Match captured speech with the configured ElevenLabs speaker library.

Only an enrolled ID identifies a speaker. Treat anonymous diarization labels as unknown
and API failures as errors. Keep audio and auxiliary transcripts in memory for this request.
"""

from __future__ import annotations

import io
import json
import re
import threading
import wave
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TypedDict, cast

import requests

from xupon.adapters.auth.elevenlabs.credentials import credential_location, load_api_key
from xupon.bootstrap.regional import message as localized
from xupon.bootstrap.regional import regional
from xupon.features.people.identification import SpeakerCancelled, SpeakerError, result
from xupon.storage.configuration import profile as stored_profile
from xupon.storage.provider_details import ProviderFailure, read_sync_error_response
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.speech_output.ports import VoiceError

TRANSCRIBE_URL = "https://api.elevenlabs.io/v1/speech-to-text"
MAX_PCM_BYTES = 16000 * 2 * 30
MAX_RESPONSE_BYTES = 2_000_000
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
ANONYMOUS_ID = re.compile(r"speaker_[0-9]+")


class SpeakerConfig(TypedDict):
    """Validated fields consumed during speaker identification."""

    enabled: bool
    speaker_ids: list[str]


def load_speaker_config() -> SpeakerConfig:
    """Validate Scribe model and enrolled identifiers before sending any audio."""
    try:
        config = stored_profile("speakers")
        if config is None:
            config = json.loads(Path("config/speakers.json").read_text())
        if (
            not isinstance(config, dict)
            or type(config.get("enabled")) is not bool
            or not isinstance(config.get("speaker_ids"), list)
            or config.get("model", "scribe_v2") != "scribe_v2"
        ):
            raise ValueError()
        identifiers = config["speaker_ids"]
        assert isinstance(identifiers, list)
        if len(identifiers) > 1000:
            raise ValueError()
        for value in identifiers:
            if (
                not isinstance(value, str)
                or not ID_PATTERN.fullmatch(value)
                or ANONYMOUS_ID.fullmatch(value)
            ):
                raise ValueError()
        return cast(SpeakerConfig, config)
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        raise SpeakerError(
            localized("identifier.check_the_ids_in_config_speakers")
        ) from error


def _check_cancelled(cancelled: threading.Event | None) -> None:
    """Raise SpeakerCancelled when a newer turn has superseded the request."""
    if cancelled is not None and cancelled.is_set():
        raise SpeakerCancelled()


def _http_error(status: int) -> str:
    """Map HTTP status to a locally authored message safe for display."""
    return {
        400: localized("identifier.elevenlabs_rejected_speaker_identification"),
        401: localized("stt.auth_error"),
        402: localized("identifier.check_your_elevenlabs_speech_to_text"),
        403: localized("identifier.check_speech_to_text_permission_and"),
        404: localized("identifier.elevenlabs_speaker_identification_is_unavailable"),
        422: localized("identifier.elevenlabs_rejected_the_audio_or_speaker"),
        429: localized("identifier.elevenlabs_speaker_identification_limit_reached"),
    }.get(
        status,
        localized("identifier.the_speaker_identification_service_is_unavailable"),
    )


def _read_json(
    response: requests.Response, cancelled: threading.Event | None
) -> dict[str, object]:
    """Decode the bounded response body, checking cancellation between HTTP chunks."""
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        _check_cancelled(cancelled)
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            raise SpeakerError(
                localized("identifier.the_speaker_identification_response_exceeds_the")
            )
        body.extend(chunk)
    _check_cancelled(cancelled)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as error:
        raise SpeakerError(
            localized("identifier.invalid_speaker_identification_response")
        ) from error
    if not isinstance(payload, dict):
        raise SpeakerError(
            localized("identifier.invalid_speaker_identification_response")
        )
    return payload


def classify_speaker(
    payload: Mapping[str, object], known_ids: set[str]
) -> dict[str, str]:
    """Require exactly one identified voice and an exact enrolled ID. Anonymous diarization labels stay unknown."""
    words = payload.get("words")
    if not isinstance(words, list):
        raise SpeakerError(
            localized(
                "identifier.speaker_identification_returned_no_speaker_information"
            )
        )
    ids = set()
    has_words = False
    missing_id = False
    for word in words:
        if not isinstance(word, dict):
            raise SpeakerError(
                localized("identifier.invalid_speaker_identification_response")
            )
        if word.get("type") != "word":
            continue
        if not isinstance(word.get("text"), str):
            raise SpeakerError(
                localized("identifier.invalid_speaker_identification_response")
            )
        if not word["text"].strip():
            continue
        has_words = True
        speaker_id = word.get("speaker_id")
        if speaker_id is None or speaker_id == "":
            missing_id = True
        elif not isinstance(speaker_id, str) or not ID_PATTERN.fullmatch(speaker_id):
            raise SpeakerError(
                localized("identifier.the_service_returned_an_invalid_speaker")
            )
        else:
            ids.add(speaker_id)
    if not has_words:
        return result(
            "idle", message=localized("identifier.too_little_speech_to_identify_a")
        )
    if missing_id:
        raise SpeakerError(
            localized("identifier.no_speaker_id_was_assigned_identification")
        )
    if len(ids) > 1:
        return result(
            "error",
            message=localized(
                "identifier.multiple_speakers_detected_identification_is_inconclusive"
            ),
        )
    if not ids:
        raise SpeakerError(
            localized("identifier.no_speaker_id_was_assigned_identification")
        )
    speaker_id = next(iter(ids))
    # A registered speaker_N still collides with an anonymous provider ID.
    known = speaker_id in known_ids and not ANONYMOUS_ID.fullmatch(speaker_id)
    return result("known" if known else "unknown", speaker_id=speaker_id)


class SpeakerIdentifier:
    """Match one utterance against the configured library using in-memory audio."""

    def __init__(
        self, config_loader: Callable[[], SpeakerConfig] = load_speaker_config
    ) -> None:
        """Reload the speaker configuration per request so enrollment changes take effect."""
        self.config_loader = config_loader

    def identify(
        self, pcm: bytes, cancelled: threading.Event | None = None
    ) -> dict[str, str]:
        """Return a display-safe identification result. Raise SpeakerCancelled when its owner cancels."""
        try:
            with provider_attempt("elevenlabs", "speaker", operation="identify"):
                return self._identify(pcm, cancelled)
        except SpeakerCancelled:
            raise
        except requests.Timeout:
            return result(
                "error",
                message=localized(
                    "identifier.elevenlabs_speaker_identification_timed_out"
                ),
            )
        except requests.RequestException:
            return result(
                "error",
                message=localized("identifier.unable_to_connect_to_elevenlabs_speaker"),
            )
        except (SpeakerError, VoiceError) as error:
            return result("error", message=str(error))

    def _identify(
        self, pcm: bytes, cancelled: threading.Event | None
    ) -> dict[str, str]:
        """Measure the attempt before converting errors to a speaker result."""
        _check_cancelled(cancelled)
        config = self.config_loader()
        if not config["enabled"]:
            return result(
                "idle",
                message=localized("identifier.speaker_identification_disabled"),
            )
        if (
            not isinstance(pcm, (bytes, bytearray))
            or len(pcm) % 2
            or len(pcm) > MAX_PCM_BYTES
        ):
            raise SpeakerError(
                localized("identifier.invalid_audio_for_speaker_identification")
            )
        if len(pcm) < 3200 or not any(pcm):
            return result(
                "idle",
                message=localized("identifier.too_little_speech_to_identify_a"),
            )
        known_ids = set(config["speaker_ids"])
        if not known_ids:
            raise SpeakerError(localized("identifier.set_the_registered_speaker_id_in"))
        key = load_api_key(credential_location())
        _check_cancelled(cancelled)
        audio = io.BytesIO()
        with wave.open(audio, "wb") as writer:
            writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            writer.writeframes(pcm)
        with requests.post(
            TRANSCRIBE_URL,
            headers={"xi-api-key": key},
            files={"file": ("speaker.wav", audio.getvalue(), "audio/wav")},
            data={
                "model_id": "scribe_v2",
                "diarize": "true",
                "use_speaker_library": "true",
                "language_code": regional().speech_code,
                "tag_audio_events": "false",
                "timestamps_granularity": "word",
            },
            timeout=(5, 20),
            allow_redirects=False,
            stream=True,
        ) as response:
            _check_cancelled(cancelled)
            if response.status_code != 200:
                raise SpeakerError(
                    _http_error(response.status_code)
                ) from ProviderFailure(
                    {
                        "reason": "http_error",
                        **read_sync_error_response(response, credentials=(key,)),
                    }
                )
            payload = _read_json(response, cancelled)
        return classify_speaker(payload, known_ids)
