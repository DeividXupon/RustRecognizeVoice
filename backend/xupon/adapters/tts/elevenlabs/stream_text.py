"""Speech segmentation for the ElevenLabs dialogue transport."""

import re

from xupon.voice_interaction.speech_output.replay import ReplayText as ReplayText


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
