"""Translate Xupon's recognized speech directions into per-passage OpenAI instructions."""

import re
from collections.abc import AsyncGenerator, AsyncIterable, Iterator
from dataclasses import dataclass

from xupon.bootstrap.regional import message
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.reactions import speech_direction
from xupon.voice_interaction.speech_output.segments import MAX_TEXT_CHARS, segment_end

_TAG = re.compile(r"\[([^\[\]]*)\]")


@dataclass(frozen=True)
class Passage:
    """Hold spoken words and trusted performance instructions in separate fields."""

    text: str
    instructions: str


class DirectedSpeech:
    """Carry a delivery style across sentences and consume a gesture once at its position."""

    def __init__(self) -> None:
        """Start each reply in the model's default voice style."""
        self._partial = ""
        self._words = ""
        self._leading = ""
        self._size = 0
        self._style = ""
        self._prefix: list[str] = []
        self._pending: list[tuple[str, bool]] = []

    def feed(self, fragment: str, *, final: bool = False) -> Iterator[Passage]:
        """Accept prepared speech deltas, buffering a tag until its closing bracket."""
        self._size += len(fragment)
        if self._size > MAX_TEXT_CHARS:
            raise VoiceError(message("streaming.the_reply_and_its_performance_tags"))
        text = self._partial + fragment
        pos = 0
        for tag in _TAG.finditer(text):
            yield from self._append(text[pos : tag.start()])
            if cue := speech_direction(tag[1]):
                self._pending.append(cue)
            else:
                yield from self._append(f"({tag[1]})")
            pos = tag.end()
        words, opening, unfinished = text[pos:].partition("[")
        self._partial = opening + unfinished
        yield from self._append(words)
        if final:
            self._words += self._leading
            yield from self._emit(
                final=True, suffix=[cue for cue, once in self._pending if once]
            )

    def _append(self, words: str) -> Iterator[Passage]:
        """Apply consecutive cues together at the next spoken word."""
        if self._pending:
            if not any(char.isalnum() for char in words):
                self._leading += words
                return
            words = self._leading + words
            self._leading = ""
            yield from self._emit(final=True)
            for cue, once in self._pending:
                if once:
                    self._prefix.append(cue)
                else:
                    self._style = cue
            self._pending.clear()
        self._words += words
        yield from self._emit(final=False)

    def _emit(
        self, *, final: bool, suffix: list[str] | None = None
    ) -> Iterator[Passage]:
        """Keep the last words available for a gesture that ends the reply."""
        while end := segment_end(self._words, final=final):
            tail = self._words[end:]
            last = not any(char.isalnum() for char in tail)
            if last and not final:
                return
            words = self._words[:end].strip()
            self._words = "" if last else tail.lstrip()
            if not any(char.isalnum() for char in words):
                continue
            instructions = []
            if self._style:
                instructions.append(f"Voice delivery for these words: {self._style}.")
            if self._prefix:
                instructions.append(
                    "Before the first word, perform these cues once in order: "
                    + ", ".join(self._prefix)
                    + "."
                )
                self._prefix.clear()
            if last and suffix:
                instructions.append(
                    "After the last word, perform these cues once in order: "
                    + ", ".join(suffix)
                    + "."
                )
            if instructions:
                instructions.append(
                    "Speak only the supplied words. Perform the cues without saying their names."
                )
            yield Passage(words, " ".join(instructions))


async def directed_stream(source: AsyncIterable[str]) -> AsyncGenerator[Passage, None]:
    """Use the same direction timing for streamed text as for a complete reply."""
    speech = DirectedSpeech()
    async for text in source:
        if not isinstance(text, str):
            raise VoiceError(
                message("streaming.invalid_text_fragment_for_speech_synthesis")
            )
        for passage in speech.feed(text):
            yield passage
    for passage in speech.feed("", final=True):
        yield passage
