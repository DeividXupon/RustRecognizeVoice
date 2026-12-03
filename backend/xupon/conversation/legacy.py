"""Run batch reply generation without blocking microphone capture."""

from __future__ import annotations

import queue
import threading
from collections.abc import Sequence

from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import (
    AnswerError,
    BatchContext,
    BatchReplyGenerator,
    Cancelled,
    HistoryItem,
    InputSource,
)
from xupon.storage.telemetry import turn
from xupon.voice_interaction.events import EventPublisher


class AnswerWorker:
    """Run one batch answer and retain at most the newest queued request."""

    def __init__(self, api: BatchReplyGenerator, emit: EventPublisher) -> None:
        """Start a generator thread and bound the published result queue."""
        self.api, self.emit = api, emit
        self.jobs: queue.Queue[
            tuple[
                int,
                str,
                threading.Event,
                tuple[HistoryItem, ...],
                str | None,
                dict[str, object] | None,
                str | None,
                str | None,
                InputSource,
            ]
        ] = queue.Queue(maxsize=1)
        self.results: queue.Queue[dict[str, object]] = queue.Queue(maxsize=16)
        self.stopped = threading.Event()
        self.cancelled: threading.Event | None = None
        self.request_id: int | None = None
        self.last_id = 0
        self.thread = threading.Thread(
            target=self._run, name="xupon-reply", daemon=True
        )
        self.thread.start()

    def start(
        self,
        request_id: int,
        text: str,
        history: Sequence[HistoryItem] = (),
        conversation_id: str | None = None,
        speaker: dict[str, object] | None = None,
        turn_id: str | None = None,
        original_message: str | None = None,
        *,
        source: InputSource = "stt",
    ) -> bool:
        """Snapshot this turn's history before enqueueing it. Reject stale IDs and empty questions."""
        if self.stopped.is_set() or request_id <= self.last_id or not text.strip():
            return False
        self.cancel()
        self.last_id = self.request_id = request_id
        self.cancelled = threading.Event()
        # Snapshot the context before enqueueing so the next interaction cannot change it.
        saved_history = tuple(turn.copy() for turn in history)
        self.jobs.put_nowait(
            (
                request_id,
                text.strip(),
                self.cancelled,
                saved_history,
                conversation_id,
                speaker,
                turn_id,
                original_message,
                source,
            )
        )
        self.emit("answer", id=request_id, phase="generating")
        return True

    def cancel(self) -> None:
        """Signal cancellation and remove any pending request."""
        if self.cancelled is not None:
            self.cancelled.set()
        self.request_id = None
        try:
            self.jobs.get_nowait()
        except queue.Empty:
            pass

    def _run(self) -> None:
        """Generate answers off the microphone thread and publish only display-safe errors."""
        while not self.stopped.is_set():
            try:
                (
                    request_id,
                    text,
                    cancelled,
                    history,
                    conversation_id,
                    speaker,
                    turn_id,
                    original_message,
                    source,
                ) = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            if cancelled.is_set():
                continue
            token = turn.set(request_id)
            try:
                if getattr(self.api, "supports_research", False) is True:

                    def on_research(
                        event: dict[str, object],
                        request_id: int = request_id,
                        cancelled: threading.Event = cancelled,
                    ) -> None:
                        """Attach research progress to its originating request while it is still active."""
                        if not cancelled.is_set() and not self.stopped.is_set():
                            self._enqueue(dict(event, id=request_id))

                    context: BatchContext = (
                        {"conversation_id": conversation_id} if conversation_id else {}
                    )
                    if (
                        turn_id is not None
                        and getattr(self.api, "uses_intent_router", False) is True
                    ):
                        context["turn_id"] = turn_id
                    if getattr(self.api, "supports_people_context", False) is True:
                        context["speaker"] = speaker
                    if original_message is not None and self.supports_request_context:
                        context["original_message"] = original_message
                    if source == "text" and self.supports_request_context:
                        context["source"] = source
                    text, message = self.api.generate(
                        text,
                        cancelled,
                        history=history,
                        on_research=on_research,
                        **context,
                    )
                elif history:
                    text, message = self.api.generate(text, cancelled, history=history)
                else:
                    text, message = self.api.generate(text, cancelled)
                result = dict(id=request_id, phase="done", text=text, message=message)
            except Cancelled:
                continue
            except AnswerError as error:
                result = dict(id=request_id, phase="error", message=str(error))
            except Exception:
                result = dict(
                    id=request_id,
                    phase="error",
                    message=localized("legacy.unable_to_generate_the_reply_try"),
                )
            finally:
                turn.reset(token)
            if not cancelled.is_set() and not self.stopped.is_set():
                self._enqueue(result)

    @property
    def supports_request_context(self) -> bool:
        """Indicate that semantic routing accepts the original STT and turn metadata."""
        return getattr(self.api, "supports_request_context", False) is True

    def _enqueue(self, result: dict[str, object]) -> None:
        """Apply backpressure only while the originating request is current."""
        # A queued reset or challenge must reach the capture owner before the answer.
        while not self.stopped.is_set() and result["id"] == self.request_id:
            try:
                self.results.put(result, timeout=0.05)
                return
            except queue.Full:
                continue

    def poll(self) -> None:
        """Publish queued events for the active request and retire it on terminal results."""
        while True:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            if result["id"] == self.request_id and not self.stopped.is_set():
                event = result.pop("event", "answer")
                if isinstance(event, str):
                    self.emit(event, **result)
                if event == "answer":
                    self.request_id = None

    def close(self) -> None:
        """Stop accepting work and release the generator after cancellation."""
        self.stopped.set()
        self.cancel()
        self.thread.join(timeout=0.2)
        close_api = getattr(self.api, "close", None)
        if close_api:
            close_api()
