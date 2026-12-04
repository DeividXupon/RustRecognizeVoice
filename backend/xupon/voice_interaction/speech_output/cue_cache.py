"""Publish one validated WAV per cue and synthesize missing feedback off the audio loop."""

import json
from collections.abc import Callable
from pathlib import Path
from queue import Full, Queue
from tempfile import NamedTemporaryFile
from threading import Lock, Thread

from filelock import FileLock

from xupon.storage.provider_details import ProviderDetails, record_failure
from xupon.storage.telemetry import log
from xupon.voice_interaction.speech_output.audio import MAX_AUDIO_BYTES, validate_wav
from xupon.voice_interaction.speech_output.ports import VoiceError


def cached_audio(path: Path | None) -> bytes | None:
    """Read and validate bounded local audio before reuse."""
    if path is not None:
        try:
            with path.open("rb") as stream:
                return validate_wav(stream.read(MAX_AUDIO_BYTES + 1))
        except (OSError, VoiceError):
            pass
    return None


def render_once(path: Path, script: str, synthesize: Callable[[str], bytes]) -> bytes:
    """Deduplicate playback and dashboard generation across processes, then publish atomically."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock")):
        if (saved := cached_audio(path)) is not None:
            return saved
        audio = validate_wav(synthesize(script))
        output = NamedTemporaryFile(dir=path.parent, delete=False)
        temporary = Path(output.name)
        try:
            with output:
                output.write(audio)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return audio


class CueGenerator:
    """Queue missing cues for one background worker without delaying the conversation."""

    def __init__(self, synthesize: Callable[[str], bytes]) -> None:
        """Keep bounded work and deduplicate paths while synthesis is pending."""
        self.synthesize = synthesize
        self.jobs: Queue[tuple[Path, str]] = Queue(maxsize=16)
        self.pending: set[Path] = set()
        self.lock = Lock()
        self.started = False

    def request(self, path: Path, script: str) -> None:
        """Schedule an uncached cue once when it is selected for playback."""
        with self.lock:
            if path in self.pending:
                return
            try:
                self.jobs.put_nowait((path, script))
            except Full:
                return
            self.pending.add(path)
            if not self.started:
                self.started = True
                Thread(target=self._run, name="xupon-audio-cues", daemon=True).start()

    def _run(self) -> None:
        """Persist completed audio and record display-safe failures for retry."""
        while True:
            path, script = self.jobs.get()
            try:
                render_once(path, script, self.synthesize)
            except Exception as error:
                details: ProviderDetails = {"operation": "audio_cue_synthesis"}
                record_failure(details, error)
                log(
                    "audio-cues",
                    "warning",
                    "audio_cue_generation_failed",
                    json.dumps(details),
                )
            finally:
                with self.lock:
                    self.pending.remove(path)
