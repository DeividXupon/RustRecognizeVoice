"""Queue batch synthesis and playback, and discard work cancelled by a newer turn."""

from __future__ import annotations

import math
import queue
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_output.playback import Playback, PlaybackError, WindowsPlayback, play_wav
from xupon.voice_interaction.speech_output.ports import BatchSpeechSynthesizer, Cancelled, VoiceError
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack, prepare_speech
from xupon.voice_interaction.speech_output.waiting_audio import Clip, WaitingAudioBank

ECHO_TAIL_S = 0.35

class VoiceRequest:
    """Group cancellation, research, waiting and reply readiness for one batch turn."""
    def __init__(self, request_id: int, delay_s: float) -> None:
        """Initialize the turn's waiting deadline in seconds and its independent playback signals."""
        self.id = request_id
        self.cancelled = threading.Event()
        self.ready = threading.Event()
        self.deadline = time.monotonic() + delay_s
        self.started = False
        self.research_started = threading.Event()
        self.research_failed = False
        self.research_found = threading.Event()
        self.found_done = threading.Event()
        self.found_done.set()
        self.final_playback_started = False
        self.metered = False


def research_loop_pcm(clip: Clip) -> bytes:
    """Apply the configured gain to a bounded mono 24 kHz loop without modifying the source WAV."""
    import numpy as np
    with wave.open(str(clip["path"]), "rb") as source:
        if (source.getframerate() != 24000 or source.getnchannels() != 1
                or source.getsampwidth() != 2 or not 0 < source.getnframes() <= 24000 * 240):
            raise VoiceError(localized("legacy.research_audio_must_be_mono_24"))
        frames = source.getnframes()
        pcm = source.readframes(frames)
    gain = clip.get("gain", .22)
    if (type(gain) not in (int, float) or not 0 <= gain <= 1
            or len(pcm) != frames * 2 or not pcm):
        raise VoiceError(localized("legacy.invalid_research_audio"))
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    return bytes(np.rint(samples * gain).clip(-32768, 32767).astype("<i2"))


def has_research_sources(sources: object) -> bool:
    """Require a usable public web source before announcing that research produced evidence."""
    if not isinstance(sources, list):
        return False
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("url"), str):
            continue
        try:
            url = urlsplit(source["url"])
            if url.scheme in ("http", "https") and url.hostname:
                return True
        except ValueError:
            continue
    return False


class VoiceWorker:
    """Serialize batch playback while synthesis and optional waiting audio run in parallel."""

    def __init__(
        self, api: BatchSpeechSynthesizer, emit: EventPublisher, backend: str = "auto",
        player_factory: Callable[[Path, str], Playback | WindowsPlayback] = play_wav,
        waiting_bank: WaitingAudioBank | None = None,
    ) -> None:
        """Start synthesis and filler workers sharing a single physical output lock."""
        self.api, self.emit, self.backend = api, emit, backend
        self.player_factory = player_factory
        self.waiting_bank = waiting_bank
        self.jobs: queue.Queue[tuple[VoiceRequest, str]] = queue.Queue(maxsize=1)
        self.waiting_jobs: queue.Queue[VoiceRequest] = queue.Queue(maxsize=1)
        self.found_jobs: queue.Queue[tuple[VoiceRequest, Clip]] = queue.Queue(maxsize=1)
        self.results: queue.Queue[dict[str, object]] = queue.Queue()
        self.level_lock = threading.Lock()
        self.latest_level: dict[str, object] | None = None
        self.stopped = threading.Event()
        self.output_active = threading.Event()
        self.output_lock = threading.Lock()
        self.play_lock = threading.Lock()
        self.muted_until = 0.0
        self.request_id: int | None = None
        self.request: VoiceRequest | None = None
        self.last_id = 0
        self.thread = threading.Thread(target=self._run, name="xupon-voice", daemon=True)
        self.waiting_thread = threading.Thread(target=self._run_waiting, name="xupon-waiting", daemon=True)
        self.found_thread = threading.Thread(target=self._run_found, name="xupon-found", daemon=True)
        self.thread.start()
        self.waiting_thread.start()
        self.found_thread.start()

    @property
    def muted(self) -> bool:
        """Suppress capture during output and its trailing echo guard."""
        return self.output_active.is_set() or time.monotonic() < self.muted_until

    def begin(self, request_id: int) -> bool:
        """Reserve the next request ID and arm optional waiting audio."""
        if self.stopped.is_set() or request_id <= self.last_id:
            return False
        self.cancel()
        self.last_id = self.request_id = request_id
        self.request = VoiceRequest(request_id, self.waiting_bank.delay_s if self.waiting_bank else 0)
        self.emit("voice", id=request_id, phase="generating")
        if self.waiting_bank:
            self.waiting_jobs.put_nowait(self.request)
        return True

    def start(self, request_id: int, text: str) -> bool:
        """Enqueue reply synthesis only for a valid, current request."""
        if self.stopped.is_set() or not text.strip():
            return False
        if request_id != self.request_id and not self.begin(request_id):
            return False
        request = self.request
        if request is None or request.started:
            return False
        request.started = True
        self.jobs.put_nowait((request, text.strip()))
        return True

    def note_research(self, request_id: int, phase: str, sources: object = None) -> bool:
        """Attach research progress to its owning turn and schedule a source cue when available."""
        request = self.request
        if (request is None or request_id != self.request_id or request.cancelled.is_set()
                or self.stopped.is_set() or phase not in ("searching", "done", "error")):
            return False
        request.research_failed = phase == "error"
        request.research_started.set()
        if (phase == "done" and has_research_sources(sources)
                and not request.research_found.is_set()
                and not request.final_playback_started):
            request.research_found.set()
            clip = self.waiting_bank.research_found_clip() if self.waiting_bank else None
            if clip is not None:
                # Final synthesis can run while the cue plays. Only reply playback waits for the
                # cue.
                request.found_done.clear()
                self.found_jobs.put_nowait((request, clip))
        return True

    def cancel(self, notify: bool = False) -> None:
        """Cancel the active request and detach pending work, optionally publishing its terminal event."""
        request_id = self.request_id
        if self.request is not None:
            self.request.cancelled.set()
            self.request.ready.set()
            self.request.found_done.set()
            self._reset_level(self.request)
        self.request_id = None
        self.request = None
        for jobs in (self.jobs, self.waiting_jobs, self.found_jobs):
            try:
                jobs.get_nowait()
            except queue.Empty:
                pass
        if notify and request_id is not None:
            self.emit("voice", id=request_id, phase="cancelled")

    def _publish(self, request: VoiceRequest, phase: str, **fields: object) -> None:
        """Queue playback progress only for the request that still owns output."""
        if not request.cancelled.is_set() and not self.stopped.is_set():
            self.results.put(dict(id=request.id, phase=phase, **fields))

    def _publish_level(self, request: VoiceRequest, level_db: float, playing: bool, expression: str | None = None) -> None:
        """Coalesce the latest dBFS and expression so UI polling cannot delay playback."""
        if request.cancelled.is_set() or self.stopped.is_set() or not math.isfinite(level_db):
            return
        with self.level_lock:
            request.metered = True
            self.latest_level = dict(id=request.id, level_db=max(-90.0, min(0.0, level_db)),
                                     playing=playing)
            if expression:
                self.latest_level["expression"] = expression

    def _reset_level(self, request: VoiceRequest) -> None:
        """Restore a silent meter after the request leaves output."""
        with self.level_lock:
            if self.latest_level is not None and self.latest_level["id"] == request.id:
                self.latest_level = None
            metered, request.metered = request.metered, False
        if metered:
            self.emit("voice_level", id=request.id, level_db=-90.0, playing=False)

    def _play(self, path: Path, request: VoiceRequest, clip: Clip | None = None, speech: str = "") -> bool:
        """Play one WAV under the shared lock and report physical playback and expression progress."""
        # A final answer may finish synthesis during a preset. Wait for its playback to end while
        # capture and the interface continue on other threads.
        with self.play_lock:
            with self.output_lock:
                found = clip is not None and clip.get("purpose") == "research_found"
                if (request.cancelled.is_set() or self.stopped.is_set()
                        or (clip is not None and not found and (request.ready.is_set()
                                                               or request.research_found.is_set()))
                        or (found and (request.research_failed or request.final_playback_started))
                        or (clip is not None and clip.get("purpose") == "research"
                            and (request.started or request.research_failed))):
                    return False
                if clip is None:
                    request.final_playback_started = True
                self.output_active.set()
            player = None
            try:
                player = self.player_factory(path, self.backend)
                if clip is not None and self.waiting_bank is not None:
                    self.waiting_bank.played(clip)
                    self._publish(request, "waiting", message=clip["label"])
                else:
                    self._publish(request, "playing")
                script = clip.get("script", "") if clip is not None else speech
                track = ExpressionTrack(script, getattr(getattr(player, "envelope", None), "duration", None))
                next_level = 0.0
                while not request.cancelled.wait(0.02) and not self.stopped.is_set() and player.active:
                    now = time.monotonic()
                    if now >= next_level:
                        level = getattr(player, "voice_level", None)
                        if isinstance(level, (int, float)):
                            self._publish_level(request, level, True, track.at(getattr(player, "position_seconds", 0.)))
                        next_level = now + .04
                if not request.cancelled.is_set() and not self.stopped.is_set():
                    error = player.completion_error()
                    if error:
                        raise VoiceError(localized("legacy.playback_failed") + error[:300])
                return True
            finally:
                try:
                    if player is not None:
                        player.stop()
                finally:
                    if request.metered:
                        self._publish_level(request, -90.0, False)
                    self.muted_until = time.monotonic() + ECHO_TAIL_S
                    self.output_active.clear()
                    if clip is not None:
                        # Publish under the lock so the event arrives before the playing
                        # notification.
                        self._publish(request, "generating")

    def _run_waiting(self) -> None:
        """Play an eligible filler only while the reply is still pending."""
        while not self.stopped.is_set():
            try:
                request = self.waiting_jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            # Wake readiness waiters on error and cancellation as well as completion.
            if request.ready.wait(max(0, request.deadline - time.monotonic())):
                continue
            if request.cancelled.is_set() or self.stopped.is_set():
                continue
            if request.research_found.is_set():
                continue
            if self.waiting_bank is None:
                continue
            clip = self.waiting_bank.choose()
            if clip is None:
                continue
            try:
                if not self._play(clip["path"], request, clip):
                    continue
                research = self.waiting_bank.research_clip()
                if research is None:
                    continue
                # Research selection may arrive after the first preset. Final text, cancellation or
                # shutdown ends the wait.
                while (not request.research_started.is_set() and not request.started
                       and not request.research_found.is_set()
                       and not request.cancelled.is_set() and not self.stopped.is_set()
                       and not request.ready.wait(.02)):
                    pass
                if (request.started or request.ready.is_set() or request.research_failed
                        or request.research_found.is_set()
                        or request.cancelled.is_set() or self.stopped.is_set()):
                    continue
                if request.ready.wait(.4):
                    continue
                if self._play(research["path"], request, research):
                    self._play_research_loop(request, stop_on_found=True)
            except Exception:
                # A preset is optional. Keep the final reply available if it fails.
                self._publish(request, "generating", message=localized("legacy.waiting_audio_unavailable"))

    def _run_found(self) -> None:
        """Announce usable research sources once for the current turn."""
        while not self.stopped.is_set():
            try:
                request, clip = self.found_jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            played = False
            try:
                played = self._play(clip["path"], request, clip)
            except Exception:
                self._publish(request, "generating", message=localized("legacy.source_found_alert_unavailable"))
            finally:
                request.found_done.set()
            if played and not request.ready.is_set():
                try:
                    self._play_research_loop(request)
                except Exception:
                    self._publish(request, "generating", message=localized("legacy.research_audio_unavailable"))

    def _play_research_loop(self, request: VoiceRequest, stop_on_found: bool = False) -> None:
        """Repeat the attenuated local loop until the reply or research stage is ready."""
        if self.waiting_bank is None:
            return
        clip = self.waiting_bank.research_loop()
        if clip is None:
            return

        def finished() -> bool:
            """Check cancellation and stage transitions before queuing another loop."""
            return (request.ready.is_set() or request.cancelled.is_set()
                    or self.stopped.is_set() or request.research_failed
                    or (stop_on_found and request.research_found.is_set()))

        if finished():
            return
        pcm = research_loop_pcm(clip)
        # A single continuous WAV avoids restarting the Windows player on each short loop. Cancel
        # it as soon as the reply is ready.
        with tempfile.TemporaryDirectory(prefix="research-loop-", dir=self._cache_dir()) as directory:
            path = Path(directory) / "typing.wav"
            remaining = 24000 * 2 * 120
            with wave.open(str(path), "wb") as writer:
                writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                while remaining > 0:
                    chunk = pcm[:remaining]
                    writer.writeframesraw(chunk)
                    remaining -= len(chunk)
            with self.play_lock:
                if finished():
                    return
                with self.output_lock:
                    self.output_active.set()
                try:
                    while not finished():
                        player = self.player_factory(path, self.backend)
                        try:
                            self._publish(request, "waiting", message=clip["label"])
                            while not finished() and player.active:
                                request.ready.wait(.02)
                            if not finished():
                                error = player.completion_error()
                                if error:
                                    raise VoiceError(localized("legacy.research_audio_failed"))
                        finally:
                            player.stop()
                finally:
                    self.muted_until = time.monotonic() + ECHO_TAIL_S
                    self.output_active.clear()
                    # Hold the lock so a late preset event cannot overwrite the voice state.
                    self._publish(request, "generating")

    def _run(self) -> None:
        """Synthesize each accepted reply, play its temporary WAV and publish a terminal result."""
        while not self.stopped.is_set():
            try:
                request, text = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            directory = None
            result = None
            try:
                audio = self.api.synthesize(text, request.cancelled)
                request.ready.set()
                if request.cancelled.is_set() or self.stopped.is_set():
                    continue
                directory = tempfile.TemporaryDirectory(prefix="tts-", dir=self._cache_dir())
                path = Path(directory.name) / "voice.wav"
                path.write_bytes(audio)
                while not request.found_done.wait(.02):
                    if request.cancelled.is_set() or self.stopped.is_set():
                        break
                if self._play(path, request, speech=prepare_speech(text)[1]):
                    result = dict(phase="done")
            except Cancelled:
                pass
            except PlaybackError as error:
                result = dict(phase="error", message=localized("legacy.speech_generated") + str(error))
            except VoiceError as error:
                result = dict(phase="error", message=str(error))
            except Exception:
                result = dict(phase="error",
                              message=localized("legacy.could_not_play_speech_check_audio"))
            finally:
                request.ready.set()
                try:
                    if directory is not None:
                        directory.cleanup()
                except Exception:
                    result = dict(phase="error", message=localized("legacy.unable_to_stop_audio_output"))
                if result:
                    self._publish(request, **result)

    @staticmethod
    def _cache_dir() -> Path:
        """Create the private directory used for temporary batch playback."""
        path = Path(".runtime/tts").resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def poll(self) -> None:
        """Publish ready state transitions and the most recent meter update."""
        while True:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            if result["id"] == self.request_id and not self.stopped.is_set():
                if result["phase"] in ("done", "error") and self.request is not None:
                    self._reset_level(self.request)
                self.emit("voice", **result)
                if result["phase"] in ("done", "error"):
                    if result["phase"] == "error" and self.request is not None:
                        self.request.cancelled.set()
                    self.request_id = None
        with self.level_lock:
            level, self.latest_level = self.latest_level, None
        if level is not None and level["id"] == self.request_id and not self.stopped.is_set():
            self.emit("voice_level", **level)

    def close(self) -> None:
        """Cancel output, stop background workers and release the request."""
        with self.output_lock:
            self.stopped.set()
            wait_for_output = self.output_active.is_set()
        self.cancel()
        # The shutdown budget covers all three workers and reaping the native player.
        deadline = time.monotonic() + (8 if wait_for_output else 0.2)
        for thread in (self.thread, self.waiting_thread, self.found_thread):
            thread.join(timeout=max(0, deadline - time.monotonic()))
