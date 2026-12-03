"""Deterministic external provider boundaries for the real legacy turn and calendar use case."""

from __future__ import annotations

import io
import threading
import wave
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence

from benchkit.catalog import ASSETS
from benchkit.signals import mark
from xupon.bootstrap.providers import ReplyOptions
from xupon.bootstrap.routed_replies import WriterBinding
from xupon.conversation.ports import HistoryItem, InputSource
from xupon.conversation.routing.batch import BatchRoutedAnswers
from xupon.conversation.routing.contracts import RouteContext, RouteStep, ToolSpec
from xupon.conversation.tools import ToolCall
from xupon.features.calendar.records import CalendarCommit, CalendarResult
from xupon.features.calendar.service import CalendarService
from xupon.voice_interaction.speech_input.ports import RecognitionEvent

QUESTION = "Schedule a benchmark appointment for January eighth."
TITLE = "Benchmark appointment"


class Recognition:
    """Return the reproducible transcript only after capture supplies real PCM and commits it."""

    def __init__(self, callback: Callable[[RecognitionEvent], None]) -> None:
        """Bind the callback to a single accepted utterance."""
        self.callback = callback
        self.heard = False
        self.sent = 0
        self.words = 0

    def send(self, pcm: bytes) -> None:
        """Publish word progress as PCM arrives so the product's text-stall timeout remains active."""
        self.sent += len(pcm)
        self.heard = self.heard or any(pcm)
        words = QUESTION.split()
        count = min(len(words), 1 + self.sent // 14400)
        if self.heard and count > self.words:
            self.words = count
            self.callback({"kind": "partial", "text": " ".join(words[:count])})

    def finish(self) -> None:
        """A completed capture yields the reference text only if speech reached this port."""
        self.callback({"kind": "done", "text": QUESTION if self.heard else ""})

    def cancel(self) -> None:
        """Release this synchronous recognition stream."""


class Recognizer:
    """Exercise the legacy recognition interface with fixed external service behavior."""

    provider, model, smart_turn = "benchmark", "reference", False

    def open_stream(self, callback: Callable[[RecognitionEvent], None]) -> Recognition:
        """Start an independent reference transcription."""
        return Recognition(callback)

    def close(self) -> None:
        """Release any resources associated with the reference service."""


class Identity:
    """Recognize the seeded test profile through the normal speaker worker."""

    def identify(self, pcm: bytes, cancelled: threading.Event) -> dict[str, str]:
        """Supply identity only for a nonempty, active utterance."""
        if not pcm or cancelled.is_set():
            return {"phase": "unknown", "speaker_id": ""}
        return {"phase": "known", "speaker_id": "BenchmarkVoice", "message": ""}


class Router:
    """Supply independent model results at the real request coordinator's provider boundary."""

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Select the reference calendar action only when its real capability is offered."""
        if payload.get("original_message") != QUESTION:
            raise ValueError("Unexpected transcript in calendar benchmark")
        if operation == "context_resolver":
            return {
                "resolved_message": QUESTION,
                "resolved_references": [],
                "relevant_context": {"current_topic": "", "history_ids": []},
                "unresolved_references": [],
                "resumes_pending": False,
            }
        if operation == "understand_intent":
            return {
                "goal": "Schedule the benchmark appointment on January 8, 2035.",
                "intent": "action",
                "explicit_requirements": ["Schedule the benchmark appointment."],
                "entities": {"title": TITLE, "date": "2035-01-08"},
                "constraints": [],
                "preferences": [],
                "implicit_inferences": [],
            }
        if operation == "decide_policy":
            available = payload.get("tools")
            if not isinstance(available, list) or not any(
                isinstance(tool, dict) and tool.get("name") == "calendario"
                for tool in available
            ):
                raise ValueError("Reference calendar capability was unavailable")
            mark("route")
            return {
                "ambiguity": {"blocking": False, "missing_required_information": []},
                "assumptions": [],
                "risk": {"action_risk": "low", "wrong_assumption_cost": "low"},
                "reason": "The speaker requested a single calendar appointment.",
                "decision": "execute_tool",
                "action": {
                    "tool": "calendario",
                    "arguments": {
                        "acao": "criar",
                        "data": "2035-01-08",
                        "titulo": TITLE,
                    },
                    "source_quote": QUESTION,
                },
            }
        if operation == "evaluate_result":
            return {
                "goal_satisfied": True,
                "requirements_satisfied": [0],
                "unmet_requirements": [],
                "reason": "The reference appointment has been scheduled.",
                "can_replan": False,
                "decision": "finalize",
                "feedback": "",
            }
        raise ValueError("Unexpected intent-model operation in calendar benchmark")

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Select the calendar capability only for the reference transcript."""
        if text != QUESTION or "tools.calendar" not in routes:
            raise ValueError("Reference calendar route was unavailable")
        mark("route")
        return (RouteStep("tools.calendar", text),)

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall:
        """Choose the calendar tool offered by the production routing catalog."""
        if not any(tool.name == "calendario" for tool in tools):
            raise ValueError("Calendar tool missing")
        return ToolCall(
            "calendario", {"acao": "criar", "data": "2035-01-08", "titulo": TITLE}
        )

    async def aclose(self) -> None:
        """The deterministic model owns no transport."""


class Writer:
    """Produce deterministic wording when the feature requests a text-only reply."""

    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Yield one reply through the normal writer contract."""
        yield "The benchmark appointment is scheduled."

    async def aclose(self) -> None:
        """Release the in-process writer."""


def writer_binding(options: ReplyOptions) -> WriterBinding:
    """Connect the writer to the packaged composition root."""
    return WriterBinding(Writer())


class Voice:
    """Return a complete synthetic WAV for the normal batch synthesis worker."""

    def synthesize(self, text: str, cancelled: threading.Event) -> bytes:
        """Render fixed speech long enough to observe cancellation during real playback."""
        if not text.strip() or cancelled.is_set():
            raise ValueError("Invalid benchmark synthesis request")
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes((ASSETS / "command.s16le").read_bytes())
        return output.getvalue()


class ObservedCalendar(CalendarService):
    """Time the production calendar transaction with the normal household authorization."""

    async def execute(
        self,
        arguments: dict[str, object],
        author: dict[str, str] | None = None,
        *,
        on_commit: CalendarCommit | None = None,
    ) -> CalendarResult:
        """Measure only committed work and count each dispatch, including unwanted retries."""
        mark("dispatch")
        value = await super().execute(arguments, author, on_commit=on_commit)
        mark("commit")
        return value


class RetryProbe(BatchRoutedAnswers):
    """Retain the exact routed request so a replay can be checked after first playback."""

    retry: Callable[[], tuple[str, str]] | None = None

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
        """Preserve conversation and turn identity for the repeated application-level request."""
        generate = super().generate
        if turn_id is None or not conversation_id:
            raise ValueError("Cannot verify a retry without the actual turn identity")

        def replay() -> tuple[str, str]:
            """Repeat the original request using the same coordinator after the measured turn."""
            return generate(
                text,
                threading.Event(),
                history,
                None,
                conversation_id,
                speaker,
                turn_id,
                original_message,
                source,
            )

        self.retry = replay
        return generate(
            text,
            cancelled,
            history,
            on_research,
            conversation_id,
            speaker,
            turn_id,
            original_message,
            source,
        )
