"""Buffer and segment the reply text shared by ElevenLabs transports."""

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import suppress

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.speech_output.ports import VoiceError

MAX_TEXT_CHARS = 5000


class ReplayText:
    """Buffer a single upstream text stream so the HTTP fallback can replay its prefix."""

    def __init__(self, source: AsyncIterable[str]) -> None:
        """Attach the upstream deltas and initialize the shared replay cursor state."""
        self.source = source
        self.chunks: list[str] = []
        self.changed = asyncio.Condition()
        self.done = False
        self.error: VoiceError | None = None
        self.size = 0

    async def produce(self) -> None:
        """Consume upstream text once, notifying readers on each delta and on completion or failure."""
        try:
            async for text in self.source:
                if not isinstance(text, str):
                    raise VoiceError(
                        localized(
                            "streaming.invalid_text_fragment_for_speech_synthesis"
                        )
                    )
                if not text:
                    continue
                self.size += len(text)
                if self.size > MAX_TEXT_CHARS:
                    raise VoiceError(
                        localized("streaming.the_reply_and_its_performance_tags")
                    )
                async with self.changed:
                    self.chunks.append(text)
                    self.changed.notify_all()
        except Exception as error:
            self.error = (
                error
                if isinstance(error, VoiceError)
                else VoiceError(localized("streaming.text_generation_was_interrupted"))
            )
        finally:
            if hasattr(self.source, "aclose"):
                with suppress(Exception):
                    await self.source.aclose()
            async with self.changed:
                self.done = True
                self.changed.notify_all()

    async def iterate(self) -> AsyncGenerator[str, None]:
        """Replay from the first delta, then wait for newly produced text or raise the producer failure."""
        index = 0
        while True:
            async with self.changed:
                await self.changed.wait_for(
                    lambda: index < len(self.chunks) or self.done
                )
                if index < len(self.chunks):
                    text = self.chunks[index]
                    index += 1
                else:
                    if self.error:
                        raise self.error
                    return
            yield text


def has_words(text: str) -> bool:
    """Check for spoken content after stripping bracketed performance cues."""
    return bool(re.sub(r"\[[^\]]*\]", "", text).strip())


def word_boundary(text: str) -> int:
    """Locate a safe split that preserves incomplete words and bracketed directions."""
    inside_tag = False
    boundary = -1
    for index, char in enumerate(text):
        if char == "[":
            inside_tag = True
        elif char == "]":
            inside_tag = False
        elif char.isspace() and not inside_tag:
            boundary = index
    return boundary
