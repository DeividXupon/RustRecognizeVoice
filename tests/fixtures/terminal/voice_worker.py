"""Launch the packaged worker with deterministic replacements at model and provider ports."""

import asyncio
import sys
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from xupon.bootstrap import streaming_worker, worker
from xupon.bootstrap.cli import run_worker
from xupon.bootstrap.providers import Providers
from xupon.conversation.ports import HistoryItem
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


class Writer:
    """Keep text generation open until the test has observed physical cancellation."""

    async def stream(
        self, question: str, history: Sequence[HistoryItem], **context: object
    ) -> AsyncGenerator[str, None]:
        """Emit the final phrase only after the test releases this turn."""
        if question != QUESTION:
            raise ValueError("Unexpected fixture transcript")
        yield "The first phrase is playing. "
        while not Path("release-writer").is_file():
            await asyncio.sleep(0.02)
        yield "The final sentence arrived."

    async def aclose(self) -> None:
        """Release the synthetic writer."""


class Synthesizer:
    """Supply PCM to the real playback queue as text becomes available."""

    async def stream(self, text: AsyncIterable[str]) -> AsyncGenerator[bytes, None]:
        """Yield one short audible PCM block per text delta."""
        async for _ in text:
            yield b"\x01\x10" * 2400

    async def aclose(self) -> None:
        """Release the synthetic voice."""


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
        for method, provider in (
            ("recognizer", Recognizer()),
            ("reply_generator", Writer()),
            ("synthesizer", Synthesizer()),
        ):
            setup.enter_context(patch.object(Providers, method, return_value=provider))
        run_worker(worker.main)


if __name__ == "__main__":
    main()
