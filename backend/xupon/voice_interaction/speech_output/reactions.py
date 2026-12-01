"""Separate text for display from speech direction and timed eye expressions."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from xupon.bootstrap.regional import message

REACTION_INSTRUCTION = message("assistant.voice", spoken=True)

# Only these directions become Audio Tags. The user-selected voice supplies the identity.
_STYLES = {
    "ameaca": "menacing, low and deliberate, savoring the decisive word",
    "proclamacao": "proud, grandiose, projecting with rising emphasis",
    "ofendido": "indignant, quick, higher pitched, clipped consonants",
    "encantado": "curious, enthusiastic, explaining patiently",
    "triunfo": "triumphant, delighted",
    "resmungo": "annoyed, muttering, trailing off",
    "espanto": "surprised",
    "sussurro": "whispering",
    "enfase": "emphatic",
    "normal": "neutral tone",
}
_EVENTS = {
    "risada": "chuckles",
    "gargalhada": "laughing",
    "suspiro": "sighs",
    "pausa curta": "short pause",
    "pausa": "short pause",
    "pausa longa": "long pause",
    "laugh": "laughing",
    "chuckle": "chuckles",
    "sigh": "sighs",
    "gasp": "gasps",
    "breath": "inhales deeply",
    "cough": "coughs",
    "throat-clearing": "clears throat",
    "short pause": "short pause",
    "long pause": "long pause",
}
_ALIASES = {
    "laughing": "laugh",
    "laughs": "laugh",
    "whispering": "sussurro",
    "shouting": "enfase",
    "grito": "enfase",
    "medium pause": "pausa",
    "idle": "neutral",
    "irritated": "annoyed",
}
_TAG = re.compile(r"(?<!\\)\[([^\]\r\n]{1,32})\]")


def _normalize(value: str) -> str:
    """Normalize accents and case before looking up a stage direction."""
    normalized = unicodedata.normalize("NFD", value.casefold())
    normalized = " ".join(
        "".join(char for char in normalized if not unicodedata.combining(char)).split()
    )
    return normalized


# The executable embeds the same catalogue that the renderer uses.
_catalog_path = next(
    parent / "contracts" / "expressions.json"
    for parent in Path(__file__).resolve().parents
    if (parent / "contracts" / "expressions.json").is_file()
)
_catalog = json.loads(_catalog_path.read_text(encoding="utf8"))
_EYES = {**_catalog["moods"], **_catalog["reactions"]}
_LABELS: dict[str, str] = {
    _normalize(entry["label"]): tag for tag, entry in _EYES.items()
}
REACTION_INSTRUCTION += message(
    "assistant.eyes", spoken=True, expressions=", ".join(_EYES)
)


def _name(value: str) -> str:
    """Resolve a recognized alias or localized label to the canonical tag name."""
    name = _normalize(value)
    # Preserve how existing Xupon directions are interpreted.
    if name in _STYLES or name in _EVENTS:
        return name
    return _ALIASES.get(name, _LABELS.get(name, name))


def _direction(name: str) -> str | None:
    """Return the native performance direction for a supported tag."""
    return _STYLES.get(name) or _EVENTS.get(name) or (name if name in _EYES else None)


# Descriptive directions already sent to ElevenLabs by the project.
_NATIVE_EYES = {
    _STYLES["ameaca"]: "mysterious",
    _STYLES["proclamacao"]: "proud",
    _STYLES["ofendido"]: "angry",
    _STYLES["encantado"]: "curious",
    _STYLES["triunfo"]: "excited",
    _STYLES["resmungo"]: "muttering",
    _STYLES["sussurro"]: "whispers",
    _STYLES["enfase"]: "loudly",
    _STYLES["normal"]: "neutral",
    "laughing": "laughs",
    "mischievous": "mischievously",
    "dryly": "deadpan",
    "delighted": "happy",
    "pleased": "happy",
    "intrigued": "curious",
    "inhales softly": "inhales deeply",
    "warm": "affectionate",
    "conversational": "friendly",
}
_GESTURES = {
    "laughs": 1.4,
    "chuckles": 0.8,
    "giggles": 1.0,
    "sighs": 1.3,
    "gasps": 0.65,
    "gulps": 0.7,
    "clears throat": 0.75,
    "yawns": 1.7,
    "crying": 2.0,
    "sobbing": 1.8,
    "coughs": 0.8,
    "inhales deeply": 1.3,
    "exhales sharply": 0.7,
    "sigh of relief": 1.5,
    "short pause": 0.45,
    "long pause": 1.2,
    "nodding": 1.1,
    "shaking": 1.1,
}
_NATIVE_TAG = re.compile(r"\[([^\]\r\n]+)\]")


def _native_eye(direction: str) -> str | None:
    """Choose a display expression, including the first recognized part of a compound direction."""
    if direction in _EYES:
        return direction
    tag = _NATIVE_EYES.get(direction)
    if tag:
        return tag
    # Local WAVs also use compound directions such as "warm, confident, brief".
    for part in direction.split(", "):
        if part in _EYES or part in _NATIVE_EYES:
            return _NATIVE_EYES.get(part, part)
    return None


def speech_direction(tag: str) -> tuple[str, bool] | None:
    """Resolve a writer tag or prepared direction and identify one-shot gestures."""
    # Prepared theatrical directions can be longer than the writer's original tags.
    direction = tag if tag in _STYLES.values() else _direction(_name(tag))
    if direction is None:
        return None
    return direction, _native_eye(direction) in _GESTURES


@dataclass
class _EyeCue:
    """Locate one expression change in synthesized text and optionally in aligned audio."""

    offset: int
    estimate: float
    tag: str
    resting: str
    aligned: float | None = None


class ExpressionTrack:
    """Tie expressive cues to played audio seconds using alignment when available."""

    def __init__(self, speech: str = "", duration: float | None = None) -> None:
        """Initialize timing estimates and index any speech already available."""
        self.cues: list[_EyeCue] = []
        self.letters = ""
        self.estimate = 0.0
        self.duration = duration
        self._aligned = 0
        self._bracket: str | None = None
        self._bracket_time = 0.0
        self._last_cue = -1
        self._restored = False
        self.style = "friendly"
        self.add(speech)

    def add(self, speech: str) -> None:
        """Index whole performance tags in a newly synthesized text fragment."""
        # Incremental parsing keeps each tag intact across LLM deltas.
        start = 0
        for match in _NATIVE_TAG.finditer(speech):
            self._words(speech[start : match.start()])
            start = match.end()
            tag = _native_eye(match[1])
            if tag:
                self.cues.append(
                    _EyeCue(len(self.letters), self.estimate, tag, self.style)
                )
                if tag in _GESTURES:
                    self.estimate += _GESTURES[tag]
                else:
                    self.style = tag
        self._words(speech[start:])

    def _words(self, words: str) -> None:
        """Estimate elapsed speech time from letters and punctuation between cues."""
        letters = "".join(c.lower() for c in words if c.isalnum())
        self.letters += letters
        self.estimate += (
            len(letters) / 14.0 + sum(words.count(c) for c in ",.!?;:") * 0.12
        )

    def align(self, data: object, chunk_start: float) -> None:
        """Bind cues to provider character timestamps relative to chunk_start seconds. Stop on alignment divergence."""
        if self._aligned < 0 or not isinstance(data, dict):
            return
        chars, times = data.get("chars"), data.get("char_start_times_ms")
        if (
            not isinstance(chars, list)
            or not isinstance(times, list)
            or len(chars) != len(times)
        ):
            return
        for token, ms in zip(chars, times):
            if (
                not isinstance(token, str)
                or type(ms) not in (int, float)
                or not math.isfinite(ms)
                or ms < 0
            ):
                continue
            when = chunk_start + ms / 1000.0
            for char in token:
                if char == "[":
                    self._bracket, self._bracket_time = "", when
                elif self._bracket is not None:
                    if char == "]":
                        tag = _native_eye(self._bracket)
                        for cue in self.cues:
                            if (
                                cue.offset == self._aligned
                                and cue.tag == tag
                                and cue.aligned is None
                            ):
                                cue.aligned = self._bracket_time
                                break
                        self._bracket = None
                    else:
                        self._bracket += char
                elif char.isalnum():
                    if self.letters[self._aligned : self._aligned + 1] != char.lower():
                        # Spelling out numbers can change the word sequence.
                        self._aligned = -1
                        return
                    # Some packets contain only spoken words. Anchor the intent to the next word
                    # and estimate the duration of any vocalization omitted by the provider.
                    for cue in self.cues:
                        if (
                            cue.offset == self._aligned
                            and cue.aligned is None
                            and cue.estimate > 0
                            and cue.tag not in _GESTURES
                            and not any(
                                other.offset == cue.offset and other.tag in _GESTURES
                                for other in self.cues
                            )
                        ):
                            cue.aligned = when
                    self._aligned += 1

    def at(self, seconds: float) -> str | None:
        """Return a changed eye expression for the playback position or None when no update is due."""
        if not self.cues:
            return None
        scale = (
            self.duration / self.estimate if self.duration and self.estimate else 1.0
        )
        latest = self._last_cue
        for i in range(latest + 1, len(self.cues)):
            cue = self.cues[i]
            if seconds < (
                cue.aligned if cue.aligned is not None else cue.estimate * scale
            ):
                break
            latest = i
        if latest < 0:
            return None
        if latest != self._last_cue:
            self._last_cue = latest
            self._restored = False
        cue = self.cues[latest]
        if cue.tag in _GESTURES:
            onset = cue.aligned if cue.aligned is not None else cue.estimate * scale
            self._restored |= seconds >= onset + _GESTURES[cue.tag] * scale
            if self._restored:
                return cue.resting
        return cue.tag


def prepare_speech(text: str) -> tuple[str, str]:
    """Return visible text and tagged speech. Escape unknown brackets before sending text to synthesis."""
    visible: list[str] = []
    speech: list[str] = []
    position = 0

    def append_words(value: str) -> None:
        """Preserve literal words in both outputs while escaping speech-only brackets."""
        visible.append(value)
        # Treat unknown or literal brackets as text so they cannot introduce arbitrary directions.
        speech.append(value.replace("[", "(").replace("]", ")"))

    for match in _TAG.finditer(text):
        name = _name(match[1])
        direction = _direction(name)
        if direction is None:
            continue
        append_words(text[position : match.start()])
        visible.append(" ")
        speech.append(f" [{direction}] ")
        position = match.end()
    append_words(text[position:])

    def normalize(value: list[str]) -> str:
        """Collapse horizontal whitespace while retaining visible paragraph boundaries."""
        return re.sub(r"[^\S\n]+", " ", "".join(value)).strip()

    return normalize(visible), normalize(speech)


class _IncrementalWhitespace:
    """Retain whitespace between deltas until the next visible character arrives."""

    def __init__(self) -> None:
        """Begin at the left edge of a new text stream."""
        self.started = False
        self.pending = ""

    def feed(self, value: str) -> str:
        """Collapse horizontal whitespace across fragment boundaries and preserve line breaks."""
        output = []
        for char in value:
            if char.isspace():
                self.pending += char
            else:
                if self.started:
                    output.append(re.sub(r"[^\S\n]+", " ", self.pending))
                self.pending = ""
                self.started = True
                output.append(char)
        return "".join(output)


class IncrementalSpeechParser:
    """Split streamed reply text into display and speech outputs without leaking incomplete directions."""

    def __init__(self) -> None:
        """Start independent whitespace and tag state for both outputs."""
        self.pending = ""
        self.previous = ""
        self.visible_text = ""
        self.speech_text = ""
        self.closed = False
        self._visible = _IncrementalWhitespace()
        self._speech = _IncrementalWhitespace()

    def _append(self, visible: str, speech: str, output: list[list[str]]) -> None:
        """Normalize and append visible and synthesized text to their respective streams."""
        visible = self._visible.feed(visible)
        speech = self._speech.feed(speech)
        self.visible_text += visible
        self.speech_text += speech
        output[0].append(visible)
        output[1].append(speech)

    def feed(self, delta: str) -> tuple[str, str]:
        """Consume one model delta, retaining a possible tag prefix until its closing bracket."""
        if self.closed:
            raise ValueError(message("audio.parser_closed"))
        self.pending += delta
        output: list[list[str]] = [[], []]
        while self.pending:
            if self.pending[0] == "[" and self.previous != "\\":
                close = self.pending.find("]")
                prefix = self.pending[1:close] if close >= 0 else self.pending[1:]
                if (
                    close < 0
                    and len(prefix) <= 32
                    and not any(c in prefix for c in "\r\n")
                ):
                    break
                if 1 <= close <= 33 and not any(c in prefix for c in "\r\n"):
                    name = _name(prefix)
                    direction = _direction(name)
                    value, self.pending = (
                        self.pending[: close + 1],
                        self.pending[close + 1 :],
                    )
                    if direction is not None:
                        self._append(" ", f" [{direction}] ", output)
                    else:
                        self._append(
                            value, value.replace("[", "(").replace("]", ")"), output
                        )
                    self.previous = "]"
                    continue
            value, self.pending = self.pending[0], self.pending[1:]
            self._append(value, value.replace("[", "(").replace("]", ")"), output)
            self.previous = value
        return "".join(output[0]), "".join(output[1])

    def finish(self) -> tuple[str, str]:
        """Flush trailing literal text and suppress a truncated known direction. Repeated calls yield empty deltas."""
        if self.closed:
            return "", ""
        output: list[list[str]] = [[], []]
        if self.pending:
            value = self.pending
            name = _name(value[1:]) if value.startswith("[") else ""
            known = (
                tuple(_STYLES)
                + tuple(_EVENTS)
                + tuple(_ALIASES)
                + tuple(_EYES)
                + tuple(_LABELS)
            )
            # Discard a direction truncated by the token limit before it can become literal speech.
            if not (name and any(tag.startswith(name) for tag in known)):
                self._append(value, value.replace("[", "(").replace("]", ")"), output)
        self.pending = ""
        self.closed = True
        return "".join(output[0]), "".join(output[1])
