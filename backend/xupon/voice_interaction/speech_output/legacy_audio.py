"""Play batch reply WAVs and local research cues through one output lock."""

from __future__ import annotations

import tempfile
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.reply_timing import reply_timing
from xupon.voice_interaction.speech_output.waiting_audio import Clip

if TYPE_CHECKING:
    from xupon.voice_interaction.speech_output.legacy import VoiceRequest, VoiceWorker

# Allow the playback echo to drain before enabling the wake detector again.
ECHO_TAIL_S = 0.35


def research_loop_pcm(clip: Clip) -> bytes:
    """Apply the configured gain to a bounded mono 24 kHz loop without modifying the source WAV."""
    import numpy as np

    with wave.open(str(clip["path"]), "rb") as source:
        if (
            source.getframerate() != 24000
            or source.getnchannels() != 1
            or source.getsampwidth() != 2
            or not 0 < source.getnframes() <= 24000 * 240
        ):
            raise VoiceError(localized("legacy.research_audio_must_be_mono_24"))
        frames = source.getnframes()
        pcm = source.readframes(frames)
    gain = clip.get("gain", 0.22)
    if (
        type(gain) not in (int, float)
        or not 0 <= gain <= 1
        or len(pcm) != frames * 2
        or not pcm
    ):
        raise VoiceError(localized("legacy.invalid_research_audio"))
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    return bytes(np.rint(samples * gain).clip(-32768, 32767).astype("<i2"))


def play(
    self: VoiceWorker,
    path: Path,
    request: VoiceRequest,
    clip: Clip | None = None,
    speech: str = "",
) -> bool:
    """Play one WAV under the shared lock and report physical playback and expression progress."""
    # A final answer may finish synthesis during a preset. Wait for its playback to end while
    # capture and the interface continue on other threads.
    with self.play_lock:
        with self.output_lock:
            found = clip is not None and clip.get("purpose") == "research_found"
            if (
                request.cancelled.is_set()
                or self.stopped.is_set()
                or (
                    clip is not None
                    and not found
                    and (request.ready.is_set() or request.research_found.is_set())
                )
                or (
                    found
                    and (request.research_failed or request.final_playback_started)
                )
                or (
                    clip is not None
                    and clip.get("purpose") == "research"
                    and (request.started or request.research_failed)
                )
            ):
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
            track = ExpressionTrack(
                script, getattr(getattr(player, "envelope", None), "duration", None)
            )
            next_level = 0.0
            while (
                not request.cancelled.wait(0.02)
                and not self.stopped.is_set()
                and player.active
            ):
                now = time.monotonic()
                if now >= next_level:
                    level = getattr(player, "voice_level", None)
                    if isinstance(level, (int, float)):
                        position = getattr(player, "position_seconds", None)
                        self._publish_level(
                            request,
                            level,
                            True,
                            track.at(position if position is not None else 0.0),
                            reply_timing(position, track.duration)
                            if clip is None and position is not None
                            else None,
                        )
                    next_level = now + 0.04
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


def play_research_loop(
    self: VoiceWorker, request: VoiceRequest, stop_on_found: bool = False
) -> None:
    """Repeat the attenuated local loop until the reply or research stage is ready."""
    if self.waiting_bank is None:
        return
    clip = self.waiting_bank.research_loop()
    if clip is None:
        return

    def finished() -> bool:
        """Check cancellation and stage transitions before queuing another loop."""
        return (
            request.ready.is_set()
            or request.cancelled.is_set()
            or self.stopped.is_set()
            or request.research_failed
            or (stop_on_found and request.research_found.is_set())
        )

    if finished():
        return
    pcm = research_loop_pcm(clip)
    # A single continuous WAV avoids restarting the Windows player on each short loop. Cancel
    # it as soon as the reply is ready.
    with tempfile.TemporaryDirectory(
        prefix="research-loop-", dir=self._cache_dir()
    ) as directory:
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
                            request.ready.wait(0.02)
                        if not finished():
                            error = player.completion_error()
                            if error:
                                raise VoiceError(
                                    localized("legacy.research_audio_failed")
                                )
                    finally:
                        player.stop()
            finally:
                self.muted_until = time.monotonic() + ECHO_TAIL_S
                self.output_active.clear()
                # Hold the lock so a late preset event cannot overwrite the voice state.
                self._publish(request, "generating")
