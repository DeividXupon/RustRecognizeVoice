"""Serialize playback and synchronize the visible envelope to the physical output."""

import asyncio
import math
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable, Callable
from typing import Protocol, TypedDict

import numpy as np

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.devices.events import HostEvent
from xupon.voice_interaction.events import EventPublisher as PlaybackPublisher
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.reply_timing import reply_timing
from xupon.voice_interaction.turns.state import Turn


class PlaybackLevels:
    """Index 20 ms PCM windows against the physical device's played-frame counter."""

    def __init__(self) -> None:
        """Retain only the envelope covering the host backlog and recent progress."""
        # The host accepts only two seconds ahead. Allow for an in-flight packet and batched events
        # while bounding the backlog.
        self.windows: deque[tuple[int, int, float]] = deque(maxlen=256)
        self.pending = bytearray()
        self.frames = 0
        self.played = 0

    @staticmethod
    def rms(pcm: bytes | bytearray) -> float:
        """Convert PCM16 power to dBFS, flooring silence at minus 90 dB."""
        if not pcm:
            return -90.0
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        power = float(np.mean(samples * samples))
        return max(-90.0, 10 * math.log10(power)) if power else -90.0

    def feed(self, pcm: bytes) -> None:
        """Partition PCM into 480-sample windows and retain an incomplete final window."""
        self.pending.extend(pcm)
        while len(self.pending) >= 960:
            self.windows.append(
                (self.frames, self.frames + 480, self.rms(self.pending[:960]))
            )
            self.frames += 480
            del self.pending[:960]

    def level(self, played: int) -> float:
        """Return the level at the acknowledged frame and silence when the playhead has stalled."""
        # When the device stops advancing, for example while waiting for more TTS, end the
        # displayed vowel with its actual playback.
        if played <= self.played:
            return -90.0
        self.played = played
        while self.windows and self.windows[0][1] < played:
            self.windows.popleft()
        if self.windows:
            start, end, level = self.windows[0]
            if start < played <= end:
                return level
        if self.frames < played <= self.frames + len(self.pending) // 2:
            return self.rms(self.pending)
        return -90.0


class PlaybackState(TypedDict):
    """Device-start, drain, error and meter state belonging to one output ID."""

    started: asyncio.Event
    done: asyncio.Event
    on_start: Callable[[], None]
    turn: Turn
    error: str | None
    expressions: ExpressionTrack | None
    levels: PlaybackLevels | None
    meter_active: bool
    reply: bool


class OutputDevice(Protocol):
    """Acknowledged 24 kHz mono PCM output shared by voice and local cues."""

    supports_barge_in: bool

    def poll_output(self) -> HostEvent | None:
        """Consume one device event without blocking or return None."""
        ...

    def begin_output(self, turn_id: int) -> None:
        """Bind a fresh output ID before writing its first PCM packet."""
        ...

    def write_output(self, turn_id: int, pcm: bytes) -> bool | None:
        """Submit aligned PCM to its owning turn and optionally report that it was replaced."""
        ...

    def finish_output(self, turn_id: int) -> None:
        """Request a drain acknowledgement after the last sample."""
        ...

    def cancel_output(self, turn_id: int) -> None:
        """Discard buffered audio for the supplied output ID."""
        ...


class ConversationDevice(OutputDevice, Protocol):
    """Output endpoint with the echo-cancellation state required for interruption."""

    waiting: bool


class AsyncOutput:
    """Serialize speech, presets and notices and wait for actual device drain."""

    def __init__(self, host: OutputDevice, publish: PlaybackPublisher) -> None:
        """Create the playback lock and start draining host events on the current event loop."""
        self.host, self.publish = host, publish
        self.lock = asyncio.Lock()
        self.pending: dict[int, PlaybackState] = {}
        self.serial = 0
        self.active_turn: int | None = None
        self.closed = False
        self.events_task = asyncio.create_task(self._events())

    async def _events(self) -> None:
        """Apply device acknowledgements to the matching output state and update the visible meter."""
        while not self.closed:
            for _ in range(128):
                event = self.host.poll_output()
                if event is None:
                    break
                kind = event.get("event", event.get("kind"))
                if kind == "device_changed":
                    self.publish("_device_changed", details=event)
                output_id = event.get("turn_id")
                state = (
                    self.pending.get(output_id) if isinstance(output_id, int) else None
                )
                if state is None or state["done"].is_set():
                    continue
                if kind == "started" and not state["started"].is_set():
                    state["started"].set()
                    state["on_start"]()
                if kind in ("started", "progress") and state["started"].is_set():
                    turn = state["turn"]
                    if (
                        state["levels"] is not None
                        and not state["done"].is_set()
                        and not turn.cancelled
                        and not turn.suppressed
                    ):
                        state["meter_active"] = True
                        played = event.get("played_frames", 0)
                        fields: dict[str, object] = {}
                        track = state["expressions"]
                        if track is not None:
                            tag = track.at(played / 24000.0)
                            if tag:
                                fields["expression"] = tag
                        if state["reply"]:
                            fields["reply_timing"] = reply_timing(
                                played / 24000.0, track.duration if track else None
                            )
                        self.publish(
                            "voice_level",
                            id=turn.id,
                            playing=True,
                            level_db=state["levels"].level(played),
                            **fields,
                        )
                elif kind in ("drained", "cancelled", "error"):
                    state["error"] = (
                        event.get(
                            "message", localized("output.audio_output_is_unavailable")
                        )
                        if kind == "error"
                        else None
                    )
                    state["done"].set()
                    self._reset_meter(state)
            await asyncio.sleep(0.01)

    def _reset_meter(self, state: PlaybackState) -> None:
        """Publish a final silent meter once after active playback ends."""
        if state["meter_active"]:
            state["meter_active"] = False
            self.publish(
                "voice_level", id=state["turn"].id, playing=False, level_db=-90.0
            )

    async def play(
        self,
        turn: Turn,
        chunks: AsyncIterable[bytes],
        on_start: Callable[[], None],
        skip: Callable[[], bool] | None = None,
        on_commit: Callable[[], None] | None = None,
        meter: bool = True,
        expressions: ExpressionTrack | None = None,
        reply: bool = False,
    ) -> bool:
        """Acquire output for one turn, respect cancellation and wait for physical completion before releasing it."""
        from xupon.voice_interaction.devices.errors import AudioHostError

        async with self.lock:
            if turn.cancelled or turn.suppressed or (skip and skip()):
                return False
            self.serial += 1
            output_id = (turn.id << 32) | self.serial
            state: PlaybackState = dict(
                started=asyncio.Event(),
                done=asyncio.Event(),
                error=None,
                on_start=on_start,
                turn=turn,
                expressions=expressions,
                levels=PlaybackLevels() if meter else None,
                meter_active=False,
                reply=reply,
            )
            self.pending[output_id] = state
            self.active_turn = turn.id
            try:
                if on_commit:
                    on_commit()
                await asyncio.to_thread(self.host.begin_output, output_id)
                frames = 0
                async for pcm in chunks:
                    if turn.cancelled or turn.suppressed:
                        raise asyncio.CancelledError()
                    if len(pcm) % 2:
                        raise ValueError(
                            localized("output.the_synthesizer_returned_incomplete_pcm")
                        )
                    for offset in range(0, len(pcm), 4800):
                        chunk = pcm[offset : offset + 4800]
                        if state["levels"] is not None:
                            state["levels"].feed(chunk)
                        frames += len(chunk) // 2
                        await asyncio.to_thread(
                            self.host.write_output, output_id, chunk
                        )
                        if state["error"]:
                            raise AudioHostError(state["error"])
                await asyncio.to_thread(self.host.finish_output, output_id)
                await asyncio.wait_for(state["done"].wait(), timeout=frames / 24000 + 5)
                if state["error"]:
                    raise AudioHostError(state["error"])
                return True
            finally:
                # Clear native buffers as well so previously sent packets cannot resume.
                state["done"].set()
                self._reset_meter(state)
                try:
                    await asyncio.to_thread(self.host.cancel_output, output_id)
                finally:
                    self.pending.pop(output_id, None)
                    self.active_turn = None

    async def close(self) -> None:
        """Stop the event consumer and wait for its cancellation to finish."""
        self.closed = True
        self.events_task.cancel()
        await asyncio.gather(self.events_task, return_exceptions=True)


async def pcm_chunks(data: bytes) -> AsyncGenerator[bytes, None]:
    """Yield bounded packets of PCM for clips already held in memory."""
    for offset in range(0, len(data), 4800):
        yield data[offset : offset + 4800]
