"""Split incremental reply text for sentence-based speech synthesis."""

import re
from collections.abc import AsyncGenerator, AsyncIterable, Iterator

from xupon.bootstrap.regional import message
from xupon.voice_interaction.speech_output.ports import VoiceError

MAX_TEXT_CHARS = 5000
# Limit the work a provider can still be doing after the client closes an interrupted request.
MAX_SEGMENT_CHARS = 400
_DIRECTION = re.compile(r"\[[^\[\]]*\]")
_SENTENCE_END = re.compile(r"[.!?](?=\s)|\n")


def segment_end(text: str, *, final: bool) -> int:
    """Return a sentence or length boundary, or zero while more text is needed."""
    match = _SENTENCE_END.search(text, 0, MAX_SEGMENT_CHARS + 1)
    if match is not None and match.end() <= MAX_SEGMENT_CHARS:
        return match.end()
    if len(text) > MAX_SEGMENT_CHARS:
        words = text[: MAX_SEGMENT_CHARS + 1].rsplit(maxsplit=1)
        return len(words[0]) if len(words) > 1 else MAX_SEGMENT_CHARS
    return len(text) if final else 0


class SpeechSegments:
    """Group incremental text into bounded chunks without speaking performance directions."""

    def __init__(self) -> None:
        """Start a new reply with no consumed text or pending segment."""
        self.pending = ""
        self.size = 0

    def feed(self, text: str, *, final: bool = False) -> Iterator[str]:
        """Yield complete sentences and cut long fragments at whitespace when possible."""
        self.size += len(text)
        if self.size > MAX_TEXT_CHARS:
            raise VoiceError(message("streaming.the_reply_and_its_performance_tags"))

        # The turn parser escapes literal brackets. Save a split direction until it closes.
        plain, opening, direction = _DIRECTION.sub(" ", self.pending + text).partition(
            "["
        )
        while plain:
            end = segment_end(plain, final=final)
            if not end:
                break
            segment, plain = plain[:end].strip(), plain[end:].lstrip()
            if any(character.isalnum() for character in segment):
                yield segment
        self.pending = plain + opening + direction


async def stream_segments(source: AsyncIterable[str]) -> AsyncGenerator[str, None]:
    """Flush the last phrase when the upstream writer completes."""
    segments = SpeechSegments()
    async for text in source:
        if not isinstance(text, str):
            raise VoiceError(
                message("streaming.invalid_text_fragment_for_speech_synthesis")
            )
        for segment in segments.feed(text):
            yield segment
    for segment in segments.feed("", final=True):
        yield segment
