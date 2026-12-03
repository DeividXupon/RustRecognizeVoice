"""Run the same routed turn on the legacy answer thread, retaining one loop for HTTP clients."""

import asyncio
import threading
from collections.abc import Callable, Sequence
from contextlib import aclosing
from contextvars import copy_context

from xupon.conversation.ports import Cancelled, HistoryItem, InputSource
from xupon.conversation.routing.replies import RoutedAnswers


class BatchRoutedAnswers:
    """Adapt the independent asynchronous router and writer to the batch worker."""

    uses_intent_router = True
    supports_people_context = True
    supports_research = True

    def __init__(self, replies: RoutedAnswers) -> None:
        """Bind the routed streaming implementation and its serialized runtime."""
        self.replies = replies
        self.structured_reply = replies.structured_reply
        self.project = replies.project
        self.supports_request_context = replies.supports_request_context
        self._runner = asyncio.Runner()
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._closed = False

    def generate(
        self,
        text: str,
        cancelled: threading.Event,
        history: Sequence[HistoryItem] = (),
        on_research: Callable[[dict[str, object]], None] | None = None,
        conversation_id: str | None = None,
        speaker: dict[str, object] | None = None,
        turn_id: str | int | None = None,
        original_message: str | None = None,
        source: InputSource = "stt",
    ) -> tuple[str, str]:
        """Collect text for one turn and relay tool events while watching the cancellation signal."""

        async def collect() -> tuple[str, str]:
            """Gather reply deltas and forward structured progress to the batch caller."""
            chunks: list[str] = []
            stream = self.replies.stream(
                text,
                history,
                conversation_id=conversation_id,
                turn_id=turn_id,
                speaker=speaker,
                original_message=original_message,
                source=source,
            )
            async with aclosing(stream):
                async for item in stream:
                    if cancelled.is_set() or self._closing.is_set():
                        raise Cancelled()
                    if isinstance(item, str):
                        chunks.append(item)
                    elif on_research:
                        on_research(item)
            return "".join(chunks), ""

        async def monitor() -> tuple[str, str]:
            """Translate the worker's cancellation event into cancellation of the active async task."""
            task = asyncio.create_task(collect())
            try:
                while not task.done():
                    if cancelled.is_set() or self._closing.is_set():
                        raise Cancelled()
                    await asyncio.wait((task,), timeout=0.025)
                return await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        with self._lock:
            try:
                if cancelled.is_set() or self._closing.is_set():
                    raise Cancelled()
                # Reuse the loop and its HTTP clients with the current worker turn's context.
                return self._runner.run(monitor(), context=copy_context())
            finally:
                if self._closing.is_set():
                    self._close_locked()

    def reset_routing_context(self) -> None:
        """Clear compact routing history when conversation memory expires."""
        self.replies.reset_routing_context()

    def _close_locked(self) -> None:
        """Close the runtime and its resources while holding the lifecycle lock."""
        if not self._closed:
            self._closed = True
            try:
                self._runner.run(self.replies.aclose())
            finally:
                self._runner.close()

    def close(self) -> None:
        """Serialize cleanup with active batch generation."""
        self._closing.set()
        with self._lock:
            self._close_locked()
