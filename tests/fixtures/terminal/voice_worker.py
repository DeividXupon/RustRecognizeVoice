"""Launch the packaged worker with deterministic replacements at model and provider ports."""

import asyncio
import sys
import threading
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.bootstrap import streaming_worker, worker
from xupon.bootstrap.cli import run_worker
from xupon.bootstrap.providers import Providers
from xupon.conversation.ports import HistoryItem
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.routing.batch import BatchRoutedAnswers
from xupon.conversation.routing.replies import RoutedAnswers, TextWriter
from xupon.conversation.tool_execution import execute_call
from xupon.conversation.tool_prompts import FUNCTION
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.research.direct import DirectResearch
from xupon.features.research.errors import ResearchError
from xupon.storage.spans import measure
from xupon.voice_interaction.devices.ports import PCM16Samples
from xupon.voice_interaction.speech_input.ports import RecognitionEvent

QUESTION = "Can you describe the sound?"


class WakeMarker:
    """Recognize the single high-amplitude marker in the synthetic host's PCM."""

    def predict(self, frame: PCM16Samples) -> dict[str, float]:
        """Return a wake score only for the marker frame."""
        return {"wake": float(frame.max() > 25000)}

    def reset(self) -> None:
        """The marker has no recurrent state."""


class Activity:
    """Model speech as non-silent PCM with a deterministic probability."""

    def reset(self) -> None:
        """There is no state between synthetic frames."""

    def probability(self, pcm: bytes) -> float:
        """Recognize the nonzero samples emitted by the synthetic device."""
        return float(any(pcm))


class Recognition:
    """Return a partial on PCM and the final transcript after a real local commit."""

    def __init__(self, callback: Callable[[RecognitionEvent], None]) -> None:
        """Bind a single utterance's event sink."""
        self.callback = callback

    def send(self, pcm: bytes) -> None:
        """Report text only after the worker forwards voiced samples."""
        if any(pcm):
            self.callback({"kind": "partial", "text": QUESTION})

    def finish(self) -> None:
        """Publish the committed final transcript."""
        self.callback({"kind": "done", "text": QUESTION})

    def cancel(self) -> None:
        """Drop the synthetic stream's unused input."""


class Recognizer:
    """Expose the same stream lifecycle as a configured speech provider."""

    provider, model, smart_turn = "fixture", "fixture", True

    def open_stream(self, callback: Callable[[RecognitionEvent], None]) -> Recognition:
        """Bind a new utterance to the packaged command transcriber."""
        return Recognition(callback)

    def close(self) -> None:
        """Release the synthetic recognizer."""


class FailedSearch:
    """Exercise the real search fallback without a network dependency."""

    name = "DDGS"

    @measure("ddgs", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Fail the first engine with a display-safe error."""
        raise ResearchError("Synthetic first engine failure")


class EvidenceSearch:
    """Return one public citation through the installed executor."""

    name = "SearXNG"

    @measure("searxng", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Supply synthetic web evidence without connecting to the Internet."""
        return {
            "engine": self.name,
            "text": "Fixture evidence",
            "sources": [
                {"title": "Public fixture source", "url": "https://example.org/voice"}
            ],
        }


async def fixture_evidence(
    call: ToolCall, result: dict[str, object]
) -> AsyncGenerator[str, None]:
    """Consume the web evidence without requiring a live reply model."""
    if result.get("text") != "Fixture evidence":
        raise ValueError("Expected the second search engine's evidence")
    yield ""


class Writer:
    """Keep text generation open until the test has observed physical cancellation."""

    async def stream(
        self, question: str, history: Sequence[HistoryItem], **context: object
    ) -> AsyncGenerator[str | dict[str, object], None]:
        """Emit the final phrase only after the test releases this turn."""
        if question != QUESTION:
            yield f"Fixture typed reply ({len(history)} prior messages): {question}"
            return
        if Path("fixture-search").is_file():
            sources = DirectResearch([FailedSearch(), EvidenceSearch()])
            async for event in execute_call(
                ToolServices(research=sources),
                ToolCall(FUNCTION, {"consulta": "Fixture public query"}),
                fixture_evidence,
            ):
                yield event
        yield "The first phrase is playing. "
        while not Path("release-writer").is_file():
            await asyncio.sleep(0.02)
        yield "The final sentence arrived."

    async def aclose(self) -> None:
        """Release the synthetic writer."""


class BatchWriter:
    """Echo each typed request through production reply and memory handling."""

    def generate(
        self,
        question: str,
        _cancelled: threading.Event,
        history: Sequence[HistoryItem] = (),
    ) -> tuple[str, str]:
        """Expose the received message and prior conversation in the terminal."""
        return f"Fixture reply ({len(history)} prior messages): {question}", ""


class Synthesizer:
    """Supply PCM to the real playback queue as text becomes available."""

    async def stream(self, text: AsyncIterable[str]) -> AsyncGenerator[bytes, None]:
        """Yield one short audible PCM block per text delta."""
        async for _ in text:
            yield b"\x01\x10" * 2400

    async def aclose(self) -> None:
        """Release the synthetic voice."""


def rate_limited_replies() -> RoutedAnswers:
    """Use the production routing stack with the gateway's shared token limit response."""
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            429,
            json={
                "error": {
                    "message": "Provider returned error",
                    "code": 429,
                    "metadata": {
                        "limit_source": "upstream_provider_shared_pool",
                        "provider_error_code": "tpm_rate_limit_exceeded",
                        "raw": "api_key=private-fixture-value",
                    },
                }
            },
        )
    )
    router = KiloIntentRouter("fixture-model", "en", transport)
    return RoutedAnswers(
        RequestOrchestrator(router), Mock(spec=TextWriter), ToolServices()
    )


def main() -> None:
    """Accept the normal launcher arguments and invoke bootstrap from its embedded snapshot."""
    if sys.argv[1:4] != ["-u", "-m", "xupon.bootstrap.worker"]:
        raise ValueError("Expected the packaged worker entry point")
    del sys.argv[1:4]
    with ExitStack() as setup:
        setup.enter_context(
            patch.object(
                streaming_worker, "load_model", return_value=(WakeMarker(), None)
            )
        )
        setup.enter_context(
            patch("xupon.voice_interaction.capture.silero.SileroVad", Activity)
        )
        setup.enter_context(
            patch(
                "xupon.voice_interaction.speech_input.transcription.SileroVad", Activity
            )
        )
        setup.enter_context(
            patch("xupon.voice_interaction.capture.smart_turn.SmartTurn", Activity)
        )
        text_only = "--text-only" in sys.argv
        replies: BatchWriter | Writer | RoutedAnswers | BatchRoutedAnswers
        if Path("fixture-router-error").is_file():
            routed = rate_limited_replies()
            replies = BatchRoutedAnswers(routed) if text_only else routed
        else:
            replies = BatchWriter() if text_only else Writer()
        for method, provider in (
            ("recognizer", Recognizer()),
            ("reply_generator", replies),
            ("synthesizer", Synthesizer()),
        ):
            setup.enter_context(patch.object(Providers, method, return_value=provider))
        run_worker(worker.main)


if __name__ == "__main__":
    main()
