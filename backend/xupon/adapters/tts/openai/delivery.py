"""Translate Xupon's recognized speech directions into per-passage OpenAI instructions."""

import re
from collections.abc import AsyncGenerator, AsyncIterable, Iterator
from dataclasses import dataclass

from xupon.bootstrap.regional import message, regional
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.reactions import speech_direction
from xupon.voice_interaction.speech_output.segments import (
    MAX_SEGMENT_CHARS,
    MAX_TEXT_CHARS,
    segment_end,
)

_TAG = re.compile(r"\[([^\[\]]*)\]")

# Describe audible changes in the provider's instructions field. The tag name
# identifies an expression in Xupon and can be mistaken for a word to read.
_SMILING = (
    "Let a smile come through in your voice, with warm, lightly rising intonation."
)
_WHISPERING = "Whisper softly and keep the words clear, as though sharing a secret."
_STYLE_INSTRUCTIONS = {
    "happy": _SMILING,
    "cheerfully": _SMILING,
    "whispers": _WHISPERING,
    "whispering": _WHISPERING,
    "sad": "Soften your voice, slow down slightly and let the pitch fall.",
    "excited": "Lift your pitch and pick up the pace with lively, varied emphasis.",
    "calm": "Keep an easy pace with gentle emphasis and a relaxed pitch.",
    "neutral": "",
    "neutral tone": "",
}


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
        self._emitted_passage = False
        self._reading = (
            f"Use natural {regional().speech_language} pronunciation when reading that "
            "language. Speak conversationally, linking words and varying emphasis with "
            "the meaning. Read only the supplied text in its original language."
        )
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
        elif not self._emitted_passage:
            yield from self._emit(final=False, first_sentence=True)

    def _append(self, words: str) -> Iterator[Passage]:
        """Apply consecutive cues together at the next spoken word."""
        if self._pending:
            if not any(char.isalnum() for char in words):
                self._leading += words
                return
            words = self._leading + words
            self._leading = ""
            style = self._style
            gestures = []
            for cue, once in self._pending:
                if once:
                    gestures.append(cue)
                else:
                    style = _STYLE_INSTRUCTIONS.get(
                        cue, f"Use this vocal delivery: {cue}."
                    )
            if gestures or style != self._style:
                yield from self._emit(final=True)
            self._prefix.extend(gestures)
            self._style = style
            self._pending.clear()
        self._words += words
        yield from self._emit(final=False)

    def _emit(
        self,
        *,
        final: bool,
        suffix: list[str] | None = None,
        first_sentence: bool = False,
    ) -> Iterator[Passage]:
        """Keep the last words available for a gesture that ends the reply."""
        while self._words:
            if len(self._words) > MAX_SEGMENT_CHARS or (
                first_sentence and not self._emitted_passage
            ):
                end = segment_end(self._words, final=False)
            elif final:
                end = len(self._words)
            else:
                return
            if not end:
                return
            tail = self._words[end:]
            last = not any(char.isalnum() for char in tail)
            if last and not final:
                return
            words = re.sub(r"[^\S\n]+", " ", self._words[:end]).strip()
            self._words = "" if last else tail.lstrip()
            if not any(char.isalnum() for char in words):
                continue
            instructions = [self._reading]
            if self._style:
                instructions.append(self._style)
            if self._prefix or (last and suffix):
                instructions.append(
                    "Perform the requested sounds without speaking their names."
                )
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
            self._emitted_passage = True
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
