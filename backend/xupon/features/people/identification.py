"""Coordinate speaker identification without blocking the current turn."""

from __future__ import annotations

import queue
import threading
from typing import Protocol, TypeVar

from xupon.bootstrap.regional import message as localized
from xupon.storage.telemetry import in_turn
from xupon.voice_interaction.events import EventPublisher

LOCAL_SPEAKER_PREFIX = "local:"


class SpeakerError(Exception):
    """A display-safe identification failure."""


class SpeakerCancelled(Exception):
    """Signals that the caller has superseded the identification request."""

    pass


def result(phase: str, speaker_id: str = "", message: str = "") -> dict[str, str]:
    """Build the stable speaker event fields shared by terminal and turn coordination."""
    return {"phase": phase, "speaker_id": speaker_id, "message": message}


T = TypeVar("T")


class SpeakerRecognizer(Protocol):
    """Identify one bounded mono PCM16 utterance."""

    def identify(self, pcm: bytes, cancelled: threading.Event, /) -> dict[str, str]:
        """Return display-safe result fields or signal cancellation."""
        ...


class SpeakerWorker:
    """Run one identification at a time and replace queued work with the newest utterance."""

    def __init__(self, api: SpeakerRecognizer, emit: EventPublisher) -> None:
        """Start the background recognizer with single-slot job and result queues."""
        self.api, self.emit = api, emit
        self.jobs: queue.Queue[tuple[int, int, threading.Event, bytes] | None] = (
            queue.Queue(maxsize=1)
        )
        self.results: queue.Queue[tuple[int, int, dict[str, str]]] = queue.Queue(
            maxsize=1
        )
        self.stopped = threading.Event()
        self.current: tuple[int, int, threading.Event] | None = None
        self.generation = 0
        self.thread = threading.Thread(
            target=self._run, name="xupon-speaker", daemon=True
        )
        self.thread.start()

    @staticmethod
    def _replace(channel: queue.Queue[T], value: T) -> None:
        """Replace a stale queue entry without blocking the capture thread."""
        while True:
            try:
                channel.put_nowait(value)
                return
            except queue.Full:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    pass

    def start(self, request_id: int, pcm: bytes) -> None:
        """Cancel the old generation and enqueue a private copy of the new utterance."""
        if self.stopped.is_set():
            return
        self.cancel()
        cancelled = threading.Event()
        self.current = (self.generation, request_id, cancelled)
        self.emit("speaker", id=request_id, **result("identifying"))
        self._replace(self.jobs, (self.generation, request_id, cancelled, bytes(pcm)))

    def cancel(self) -> None:
        """Signal in-flight cancellation and discard results from superseded generations."""
        self.generation += 1
        if self.current is not None:
            self.current[2].set()
        self.current = None
        for channel in (self.jobs, self.results):
            while True:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    break

    def _run(self) -> None:
        """Run recognition off the capture thread and translate unexpected errors into local messages."""
        while not self.stopped.is_set():
            try:
                job = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            if job is None:
                return
            generation, request_id, cancelled, pcm = job
            if cancelled.is_set():
                continue
            try:
                with in_turn(request_id):
                    fields = self.api.identify(pcm, cancelled)
            except SpeakerCancelled:
                continue
            except SpeakerError as error:
                fields = result("error", message=str(error))
            except Exception:
                fields = result(
                    "error",
                    message=localized(
                        "identification.could_not_identify_the_speaker", spoken=True
                    ),
                )
            if not self.stopped.is_set() and not cancelled.is_set():
                self._replace(self.results, (generation, request_id, fields))

    def poll(self) -> None:
        """Publish results only when both generation and request ID still match."""
        while True:
            try:
                generation, request_id, fields = self.results.get_nowait()
            except queue.Empty:
                break
            if (
                self.current is not None
                and generation == self.generation
                and request_id == self.current[1]
                and not self.stopped.is_set()
            ):
                self.emit("speaker", id=request_id, **fields)

    def close(self) -> None:
        """Stop the recognizer thread and discard outstanding speaker work."""
        self.stopped.set()
        self.cancel()
        self._replace(self.jobs, None)
        self.thread.join(timeout=0.15)
