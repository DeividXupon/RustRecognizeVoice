"""List cue availability and atomically publish a missing preview after synthesis."""

import base64
from collections.abc import Callable

from xupon.features.dashboard.settings import InputError
from xupon.voice_interaction.speech_output.cue_cache import cached_audio, render_once
from xupon.voice_interaction.speech_output.cue_audio import CueLibrary, spoken_text


def read(library: CueLibrary) -> list[dict[str, object]]:
    """Expose catalog text and cache availability without returning host paths."""
    manifest = library.manifest()
    return [
        {
            "id": cue.id,
            "group": cue.group,
            "text": spoken_text(cue.script) or cue.label if cue.script else cue.label,
            "script": cue.script or cue.label,
            "generated": library.existing(cue, manifest) is not None,
            "can_generate": cue.script is not None,
        }
        for cue in library.cues.values()
    ]


def play(
    library: CueLibrary, ident: object, synthesize: Callable[[str], bytes]
) -> dict[str, object]:
    """Return an existing WAV or generate the allowlisted cue and save it for reuse."""
    if not isinstance(ident, str) or ident not in library.cues:
        raise InputError("audio_cue_missing")
    cue = library.cues[ident]
    audio = cached_audio(library.existing(cue, library.manifest()))
    if audio is None:
        if cue.path is None or cue.script is None:
            raise InputError("audio_cue_missing")
        audio = render_once(cue.path, cue.script, synthesize)
    return {"audio": base64.b64encode(audio).decode("ascii")}
