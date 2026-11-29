"""Match a single captured voice against approved local enrollment recordings."""

from __future__ import annotations

import stat
import threading
import wave
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np

from xupon.adapters.speaker_identification.sherpa_onnx.model import (
    MAX_SAMPLES,
    SAMPLE_RATE,
    CampPlus,
    Vector,
    speech_samples,
    unit_vector,
)
from xupon.bootstrap.regional import message as localized
from xupon.features.people.identification import (
    LOCAL_SPEAKER_PREFIX,
    SpeakerCancelled,
    SpeakerError,
    result,
)
from xupon.storage.spans import measure

MIN_SIMILARITY = 0.65
MIN_SEPARATION = 0.10
FileVersion = tuple[int, int, int, int, int]
CachedEmbedding = tuple[FileVersion, Vector | None]


def check_cancelled(cancelled: threading.Event) -> None:
    """Discard results from a superseded utterance, including after native inference."""
    if cancelled.is_set():
        raise SpeakerCancelled()


def read_recording(path: Path) -> Vector | None:
    """Read a bounded portion of an approved mono 16 kHz PCM16 WAV."""
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (
            1,
            2,
            SAMPLE_RATE,
        ):
            return None
        frames = min(wav.getnframes(), MAX_SAMPLES)
        pcm = wav.readframes(frames)
    return speech_samples(pcm) if len(pcm) == 2 * frames else None


def match_voice(query: Vector, profiles: Mapping[str, Vector]) -> str:
    """Require a strong cosine match with clear separation from the next profile."""
    scores = sorted(
        ((float(np.dot(query, vector)), ident) for ident, vector in profiles.items()),
        reverse=True,
    )
    if not scores or scores[0][0] < MIN_SIMILARITY:
        return ""
    score, ident = scores[0]
    if len(scores) > 1 and score - scores[1][0] < MIN_SEPARATION:
        return ""
    return ident


class SherpaSpeakerIdentifier:
    """Identify speakers locally with a per-worker cache of enrollment vectors."""

    model = "cam++-int8"

    def __init__(
        self, directory: Path, recordings: Callable[[], Mapping[str, Sequence[Path]]]
    ) -> None:
        """Defer downloads and model loading to the speaker thread."""
        self.directory = directory
        self.recordings = recordings
        self._encoder: CampPlus | None = None
        self._cache: dict[Path, CachedEmbedding] = {}

    def _recording_vector(self, encoder: CampPlus, path: Path) -> Vector | None:
        """Reuse only a vector whose recording file is still the same version."""
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                return None
            version = (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )
            previous = self._cache.get(path)
            if previous is not None and previous[0] == version:
                return previous[1]
            waveform = read_recording(path)
        except (OSError, EOFError, wave.Error):
            return None
        vector = encoder.embed(waveform) if waveform is not None else None
        self._cache[path] = (version, vector)
        return vector

    def _profiles(
        self,
        encoder: CampPlus,
        enrollments: Mapping[str, Sequence[Path]],
        cancelled: threading.Event,
    ) -> dict[str, Vector]:
        """Average approved readings per person and drop deleted or revised recordings."""
        paths_in_use = {path for paths in enrollments.values() for path in paths}
        self._cache = {
            path: entry for path, entry in self._cache.items() if path in paths_in_use
        }
        profiles = {}
        for ident, paths in enrollments.items():
            vectors = []
            for path in paths:
                check_cancelled(cancelled)
                vector = self._recording_vector(encoder, path)
                if vector is not None:
                    vectors.append(vector)
            if (
                vectors
                and (average := unit_vector(np.mean(vectors, axis=0))) is not None
            ):
                profiles[ident] = average
        return profiles

    @measure("sherpa_onnx", "speaker")
    def identify(self, pcm: bytes, cancelled: threading.Event, /) -> dict[str, str]:
        """Return an enrolled local ID only for a confident, current match."""
        check_cancelled(cancelled)
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise SpeakerError(
                localized("identifier.invalid_audio_for_speaker_identification")
            )
        waveform = speech_samples(pcm)
        if waveform is None:
            return result(
                "idle", message=localized("identifier.too_little_speech_to_identify_a")
            )
        enrollments = self.recordings()
        check_cancelled(cancelled)
        if not enrollments:
            self._cache.clear()
            return result(
                "unknown", message=localized("identifier.sherpa_no_enrollment")
            )
        if self._encoder is None:
            self._encoder = CampPlus(self.directory)
        check_cancelled(cancelled)
        query = self._encoder.embed(waveform)
        check_cancelled(cancelled)
        if query is None:
            return result("unknown")
        profiles = self._profiles(self._encoder, enrollments, cancelled)
        check_cancelled(cancelled)
        if not profiles:
            return result(
                "unknown", message=localized("identifier.sherpa_no_enrollment")
            )
        ident = match_voice(query, profiles)
        return (
            result("known", speaker_id=LOCAL_SPEAKER_PREFIX + ident)
            if ident
            else result("unknown")
        )
