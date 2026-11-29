"""Apply local endpoint decisions to the active speech revision."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

from xupon.voice_interaction.capture.command import INITIAL_SPEECH_MS, SILENCE_MS

if TYPE_CHECKING:
    from xupon.voice_interaction.speech_input.transcription import CommandTranscriber

SMART_SILENCE_MIN_MS = 500
SMART_SILENCE_MAX_MS = 2_500


def unfinished_thought(text: str) -> bool:
    """Recognize a trailing hesitation that warrants a longer local silence window."""
    text = "".join(
        c
        for c in unicodedata.normalize("NFD", text.casefold())
        if not unicodedata.combining(c)
    )
    words = re.findall(r"\w+", text)
    if words[:1] == ["xupon"]:
        words = words[1:]
    if not words:
        return False
    if all(word in {"um", "uh", "hmm", "erm"} for word in words):
        return True
    if words[-1] in {"the", "with", "because", "about", "but"} or " ".join(words) in {
        "let me think",
        "i was wondering",
        "i just wanted to",
        "i have a question about",
    }:
        return True
    if all(
        word in {"eh", "e", "hum", "hmm", "ahn", "ah", "uh", "tipo"} for word in words
    ):
        return True
    if words[-1] in {
        "em",
        "com",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "sobre",
        "para",
        "pra",
        "por",
        "se",
        "mas",
        "uma",
        "um",
        "o",
        "a",
        "os",
        "as",
        "eh",
        "ahn",
        "hmm",
        "hum",
    }:
        return True
    if words[-1] in {"e", "que", "porque"} and not text.rstrip().endswith("?"):
        return True
    phrase = " ".join(
        word
        for index, word in enumerate(words)
        if index == 0 or word != words[index - 1]
    )
    return phrase in {
        "tenho uma duvida",
        "estou com uma duvida",
        "to com uma duvida",
        "uma duvida",
        "com uma duvida",
        "eu queria",
        "eu quero",
        "queria saber",
        "eu queria saber",
        "deixa eu pensar",
        "deixe eu pensar",
        "como e que",
    }


def thinking(self: CommandTranscriber) -> bool:
    """Combine unfinished transcript evidence with the local turn detector."""
    return unfinished_thought(self.text) or self.turn_incomplete


def silence_limit(self: CommandTranscriber) -> None:
    """Adapt the endpoint timeout to hesitation and local detector availability."""
    if self.capture is None:
        return
    if not self.listening_feedback:
        return
    if self._thinking():
        self.capture.silence_limit_ms = self.hesitation_ms
    elif self.provides_partials and not self.words:
        # The first Scribe partial can arrive after the first pause.
        self.capture.silence_limit_ms = INITIAL_SPEECH_MS
    else:
        self.capture.silence_limit_ms = (
            SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS
        )


def check_turn(self: CommandTranscriber) -> None:
    """Apply only results for the current speech revision and submit new eligible audio tails."""
    capture = self.capture
    if self.turn_detector is None or capture is None or capture.done:
        return
    revision = capture.voice_revision
    if revision != self.last_voice_revision:
        self.turn_detector.reset()
        self.last_voice_revision = revision
        self.pending_turn_token = self.last_turn_check_ms = None
        self.turn_incomplete = False
    result = self.turn_detector.poll()
    if result is not None and result["token"] == self.pending_turn_token:
        self.pending_turn_token = None
        self.endpoint_metrics.append(
            {
                "elapsed_ms": capture.elapsed_ms,
                "silence_ms": capture.silence_ms,
                "probability": result["probability"],
                "duration_ms": result["duration_ms"],
                "error": result["error"],
            }
        )
        if result["error"]:
            self.turn_detector_issue = result["error"]
            self.turn_detector.close(wait=False)
            self.turn_detector = None
            capture.silence_limit_ms = SILENCE_MS
            self._silence_limit()
            if (
                capture.silence_ms >= capture.silence_limit_ms
                and not capture.candidate_ms
            ):
                capture.stop("silence")
        elif result["probability"] is None:
            return
        elif self.listening_feedback and (
            unfinished_thought(self.text)
            or (self.provides_partials and not self.words)
            or result["probability"] <= 0.5
        ):
            self.turn_incomplete = result["probability"] <= 0.5
            self._silence_limit()
        elif (
            result["probability"] > 0.5
            and capture.has_voice
            and capture.silence_ms >= SMART_SILENCE_MIN_MS
            and not capture.candidate_ms
        ):
            capture.stop("semantic")
    if (
        self.turn_detector is not None
        and not capture.done
        and capture.has_voice
        and not capture.candidate_ms
        and capture.silence_ms >= SMART_SILENCE_MIN_MS
        and self.pending_turn_token is None
        and (
            self.last_turn_check_ms is None
            or capture.processed_ms - self.last_turn_check_ms >= SMART_SILENCE_MIN_MS
        )
    ):
        self.last_turn_check_ms = capture.processed_ms
        self.pending_turn_token = (self.turn_epoch, revision, capture.processed_ms)
        self.turn_detector.submit(self.pending_turn_token, capture.audio)
