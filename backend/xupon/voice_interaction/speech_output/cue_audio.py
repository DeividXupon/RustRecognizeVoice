"""Resolve local feedback cues for a speech language and a specific synthesis voice."""

import hashlib
import json
import random
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from xupon.bootstrap.regional import regional
from xupon.voice_interaction.speech_output.cue_cache import CueGenerator
from xupon.voice_interaction.speech_output.cue_profiles import (
    BUNDLED_ASSETS,
    BUNDLED_DIRECTORY,
    ERROR_ID,
    PERSONAL,
)
from xupon.voice_interaction.speech_output.error_audio import load_error_clip
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.waiting_audio import (
    Clip,
    WaitingAudioBank,
    WaitingSettings,
    cached_clip,
    cached_research_loop,
    load_bank,
)


def spoken_text(script: str) -> str:
    """Remove fixed stage directions for display and voices that read plain text."""
    return re.sub(r"\[[^\[\]]+\]", "", script).strip()


@dataclass(frozen=True)
class Cue:
    """A catalog entry and its cache location for the selected voice."""

    id: str
    label: str
    script: str | None
    group: str
    path: Path | None = None


class CueLibrary:
    """Share immutable generated WAVs between preview and conversation playback."""

    def __init__(
        self,
        ident: str,
        settings: WaitingSettings,
        voice_key: Mapping[str, object],
        eleven_voice: Mapping[str, object] | None = None,
    ) -> None:
        """Resolve cache paths for the effective voice and load the locale's preset catalog."""
        self.settings = settings
        directory = self.settings["directory"]
        self.directory = (
            BUNDLED_ASSETS if directory == BUNDLED_DIRECTORY else Path(directory)
        )
        self.eleven_voice = eleven_voice if ident == PERSONAL else None
        language = regional().speech_language
        key = json.dumps([language, voice_key], sort_keys=True, ensure_ascii=False)
        if ident != PERSONAL:
            key += ident
        self.cache = Path("data/audio-cues") / hashlib.sha256(key.encode()).hexdigest()
        self.presets = {preset["id"]: preset for preset in self.settings["presets"]}
        self.cues: dict[str, Cue] = {}
        for ident, preset in self.presets.items():
            purpose = preset.get("purpose", "waiting")
            group = (
                f"farewell_{preset.get('outcome', 'answered')}"
                if purpose == "farewell"
                else purpose
            )
            self.cues[ident] = self._spoken(
                ident, preset["label"], preset["script"], group
            )
        if (loop := self.settings.get("research_loop")) and loop["enabled"]:
            self.cues[loop["id"]] = Cue(
                loop["id"], loop["label"], None, "research_loop"
            )

    def _spoken(self, ident: str, label: str, script: str, group: str) -> Cue:
        """Invalidate a cue's current cache when its text or acting directions change."""
        digest = hashlib.sha256(script.encode()).hexdigest()
        return Cue(ident, label, script, group, self.cache / f"{ident}-{digest}.wav")

    def manifest(self) -> dict[str, object]:
        """Read the legacy audio manifest when available, without creating directories."""
        try:
            value = json.loads(
                (self.directory / "manifest.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def existing(self, cue: Cue, manifest: dict[str, object]) -> Path | None:
        """Find freshly generated or verified legacy audio for a preview."""
        if cue.path is not None and cue.path.is_file():
            return cue.path
        if cue.id == ERROR_ID:
            notice = (
                load_error_clip(expected_text=cue.script) if self.eleven_voice else None
            )
            if (
                notice
                and self.eleven_voice
                and notice["voice_id"] == self.eleven_voice.get("voice_id")
                and (
                    notice["legacy"]
                    or notice["model"] == self.eleven_voice.get("model")
                )
            ):
                return notice["path"]
        elif cue.script is None:
            loop = self.research_loop(manifest)
            if loop:
                return loop["path"]
        elif self.eleven_voice and isinstance(entry := manifest.get(cue.id), dict):
            try:
                clip = cached_clip(
                    self.directory, self.presets[cue.id], entry, self.eleven_voice
                )
            except VoiceError:
                return None
            if clip:
                return clip["path"]
        return None

    def research_loop(self, manifest: dict[str, object]) -> Clip | None:
        """Load the optional ambient recording with its original mix settings."""
        return cached_research_loop(
            self.directory,
            self.settings.get("research_loop"),
            manifest,
            self.eleven_voice,
        )

    def generated_clips(self, purpose: str) -> list[Clip]:
        """Offer configured cues at their eventual cache paths for selection by purpose."""
        clips: list[Clip] = []
        for ident, preset in self.presets.items():
            if preset.get("purpose", "waiting") != purpose:
                continue
            cue = self.cues[ident]
            if cue.path:
                clip: Clip = {
                    "id": ident,
                    "label": cue.label,
                    "script": preset["script"],
                    "path": cue.path,
                    "purpose": purpose,
                }
                if purpose == "farewell":
                    clip["outcome"] = preset.get("outcome", "answered")
                    clip["weight"] = preset.get("weight", 1)
                if purpose == "research_loop":
                    clip["gain"] = 0.65
                clips.append(clip)
        return clips

    def generated_error(self, generator: CueGenerator) -> Path | None:
        """Resolve the current voice's generated service-failure prompt."""
        choices = [cue for cue in self.cues.values() if cue.group == "error"]
        if not choices:
            return None
        cue = random.choice(choices)
        path = self.existing(cue, {})
        if path is None and cue.path is not None and cue.script:
            generator.request(cue.path, cue.script)
        return path

    def bank(self, synthesize: Callable[[str], bytes]) -> WaitingAudioBank | None:
        """Keep legacy playback choices and make dashboard-generated cues available during turns."""
        if not self.settings["enabled"]:
            return None
        voice = self.eleven_voice
        legacy = load_bank(lambda: voice, self.settings) if voice is not None else None
        bank = legacy or WaitingAudioBank(
            [],
            self.settings["delay_ms"] / 1000,
            research_loop=self.research_loop(self.manifest()),
        )
        bank.generated = self.generated_clips
        generator = CueGenerator(synthesize)
        bank.request_generation = generator.request
        bank.generated_error = lambda: self.generated_error(generator)
        return bank
