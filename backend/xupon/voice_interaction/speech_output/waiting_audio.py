"""Load verified local audio clips that can play while a reply is being prepared."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from xupon.bootstrap.regional import message as localized, regional


class Preset(TypedDict):
    """Local script and selection metadata for one fixed voice cue."""

    id: str
    label: str
    script: str
    purpose: NotRequired[str]
    outcome: NotRequired[str]
    weight: NotRequired[int]


class Clip(TypedDict):
    """Verified local WAV and display label, plus optional selection and mixing settings."""

    id: str
    label: str
    path: Path
    script: NotRequired[str]
    purpose: NotRequired[str]
    outcome: NotRequired[str]
    weight: NotRequired[int]
    gain: NotRequired[float]


class LoopSettings(TypedDict):
    """Research-loop file relative to the configured audio directory."""

    enabled: bool
    id: str
    label: str
    file: str
    gain: float


class WaitingSettings(TypedDict):
    """Validated settings for the locale's optional waiting-audio bank."""

    enabled: bool
    directory: str
    delay_ms: int
    presets: list[Preset]
    research_loop: NotRequired[LoopSettings]


def fingerprint(config: Mapping[str, object], script: str) -> str:
    """Hash the voice settings and script that determine whether cached audio is reusable."""
    profile = {
        key: config[key]
        for key in (
            "provider",
            "voice_id",
            "model",
            "language_code",
            "stability",
            "base_direction",
        )
    }
    return hashlib.sha256(
        json.dumps([profile, script], sort_keys=True).encode()
    ).hexdigest()


def load_settings(path: str | Path | None = None) -> WaitingSettings:
    """Validate the locale's preset IDs, weights, scripts, delay and optional loop before reading the cache."""
    if path is None:
        path = legacy_settings_path(regional().speech_code)
        if not path.is_file():
            return empty_settings(regional().speech_code)
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        type(config["enabled"]) is not bool
        or type(config["delay_ms"]) is not int
        or not 0 <= config["delay_ms"] <= 10000
        or not isinstance(config["directory"], str)
        or not config["directory"].strip()
        or not isinstance(config["presets"], list)
    ):
        raise ValueError(localized("waiting_audio.invalid_waiting_audio_configuration"))
    ids = set()
    for preset in config["presets"]:
        if (
            not re.fullmatch(r"[a-z0-9-]{1,80}", preset["id"])
            or preset["id"] in ids
            or not isinstance(preset["label"], str)
            or not preset["label"].strip()
            or not isinstance(preset["script"], str)
            or not 1 <= len(preset["script"].strip()) <= 600
            or preset.get("purpose", "waiting")
            not in (
                "waiting",
                "research",
                "research_found",
                "listening",
                "farewell",
                "error",
            )
            or (
                preset.get("purpose") == "farewell"
                and preset.get("outcome", "answered") not in ("answered", "incomplete")
            )
            or type(preset.get("weight", 1)) is not int
            or not 1 <= preset.get("weight", 1) <= 10
        ):
            raise ValueError(localized("voice.invalid_waiting_audio_script"))
        ids.add(preset["id"])
    loop = config.get("research_loop")
    if loop is not None:
        if (
            not isinstance(loop, dict)
            or type(loop.get("enabled")) is not bool
            or not isinstance(loop.get("id"), str)
            or not re.fullmatch(r"[a-z0-9-]{1,80}", loop["id"])
            or loop["id"] in ids
            or not isinstance(loop.get("label"), str)
            or not loop["label"].strip()
            or not isinstance(loop.get("file"), str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,100}\.wav", loop["file"])
            or type(loop.get("gain")) not in (int, float)
            or not math.isfinite(loop["gain"])
            or not 0 < loop["gain"] <= 1
        ):
            raise ValueError(
                localized("waiting_audio.invalid_research_sound_check_the_file")
            )
    return cast(WaitingSettings, config)


def legacy_settings_path(speech_code: str) -> Path:
    """Locate an installation's previous feedback catalog or its private migrated copy."""
    name = "waiting-audio.json" if speech_code == "pt" else "waiting-audio.en.json"
    original = Path("config") / name
    return original if original.is_file() else Path("data/audio-cues/personal") / name


def empty_settings(speech_code: str) -> WaitingSettings:
    """Start a catalog with no personal speech presets."""
    directory = "data/waiting-audio" if speech_code == "pt" else "data/waiting-audio/en"
    return {"enabled": True, "directory": directory, "delay_ms": 1000, "presets": []}


def cached_clip(
    directory: str | Path,
    preset: Preset,
    entry: Mapping[str, object] | None,
    voice_config: Mapping[str, object],
) -> Clip | None:
    """Verify voice fingerprint, file checksum and WAV format before offering a preset for playback."""
    from xupon.voice_interaction.speech_output.audio import validate_wav

    if not entry or entry.get("fingerprint") != fingerprint(
        voice_config, preset["script"]
    ):
        return None
    path = Path(directory) / (preset["id"] + ".wav")
    try:
        audio = path.read_bytes()
        if hashlib.sha256(audio).hexdigest() != entry.get("sha256"):
            return None
        validate_wav(audio)
    except (OSError, ValueError):
        return None
    clip: Clip = dict(
        id=preset["id"],
        label=preset["label"],
        path=path.resolve(),
        script=preset["script"],
        purpose=preset.get("purpose", "waiting"),
    )
    if clip["purpose"] == "farewell":
        clip["weight"] = preset.get("weight", 1)
        clip["outcome"] = preset.get("outcome", "answered")
    return clip


class WaitingAudioBank:
    """Select verified local clips by purpose and remember the last clip actually played."""

    def __init__(
        self,
        clips: Sequence[Clip],
        delay_s: float = 1.0,
        rng: random.Random | None = None,
        research_loop: Clip | None = None,
    ) -> None:
        """Partition clips by purpose and keep independent repetition history for each category."""
        self.clips = [
            clip for clip in clips if clip.get("purpose", "waiting") == "waiting"
        ]
        self._research_clips = [
            clip for clip in clips if clip.get("purpose") == "research"
        ]
        self._research_found_clips = [
            clip for clip in clips if clip.get("purpose") == "research_found"
        ]
        self._listening_clips = [
            clip for clip in clips if clip.get("purpose") == "listening"
        ]
        self._farewell_clips = [
            clip for clip in clips if clip.get("purpose") == "farewell"
        ]
        self._research_loop = research_loop
        self.delay_s = delay_s
        self.rng = rng or random.SystemRandom()
        self.last_id: str | None = None
        self.last_research_id: str | None = None
        self.last_research_found_id: str | None = None
        self.last_listening_id: str | None = None
        self.last_farewell_id: str | None = None
        self.last_farewell_ids: dict[str, str | None] = {
            "answered": None,
            "incomplete": None,
        }
        self.generated: Callable[[str], Sequence[Clip]] | None = None
        self.generated_error: Callable[[], Path | None] | None = None
        self.request_generation: Callable[[Path, str], None] | None = None

    def _available(self, purpose: str, originals: Sequence[Clip]) -> list[Clip]:
        """Prefer newly generated cues while retaining compatible local recordings."""
        clips = {clip["id"]: clip for clip in originals}
        if self.generated:
            for clip in self.generated(purpose):
                if clip["id"] not in clips or clip["path"].is_file():
                    clips[clip["id"]] = clip
        return list(clips.values())

    def _ready(self, clip: Clip) -> Clip | None:
        """Queue a first-use generation while leaving the current reply free to continue."""
        if self.request_generation and not clip["path"].is_file():
            if script := clip.get("script"):
                self.request_generation(clip["path"], script)
            return None
        return clip

    def farewell_clip(self, kind: str = "answered") -> Clip | None:
        """Choose a weighted farewell for the outcome and avoid its previous clip when possible."""
        if kind not in self.last_farewell_ids:
            return None
        group = [
            clip
            for clip in self._available("farewell", self._farewell_clips)
            if clip.get("outcome", "answered") == kind
        ]
        candidates = [
            clip for clip in group if clip["id"] != self.last_farewell_ids[kind]
        ]
        candidates = candidates or group
        return (
            self._ready(
                self.rng.choices(
                    candidates, weights=[c.get("weight", 1) for c in candidates], k=1
                )[0]
            )
            if candidates
            else None
        )

    def listening_clip(self) -> Clip | None:
        """Select a listening cue while avoiding an immediate repeat."""
        clips = self._available("listening", self._listening_clips)
        candidates = [clip for clip in clips if clip["id"] != self.last_listening_id]
        return self._ready(self.rng.choice(candidates or clips)) if clips else None

    def choose(self) -> Clip | None:
        """Draw a normal waiting cue from available alternatives."""
        clips = self._available("waiting", self.clips)
        candidates = [clip for clip in clips if clip["id"] != self.last_id]
        return self._ready(self.rng.choice(candidates or clips)) if clips else None

    def played(self, clip: Clip) -> None:
        """Update repetition history only after a clip has actually started."""
        if clip.get("purpose", "waiting") == "waiting":
            self.last_id = clip["id"]
        elif clip.get("purpose") == "research":
            self.last_research_id = clip["id"]
        elif clip.get("purpose") == "research_found":
            self.last_research_found_id = clip["id"]
        elif clip.get("purpose") == "listening":
            self.last_listening_id = clip["id"]
        elif clip.get("purpose") == "farewell":
            self.last_farewell_id = clip["id"]
            self.last_farewell_ids[clip.get("outcome", "answered")] = clip["id"]

    def research_clip(self) -> Clip | None:
        """Choose a cue for the start of research."""
        clips = self._available("research", self._research_clips)
        candidates = [clip for clip in clips if clip["id"] != self.last_research_id]
        return self._ready(self.rng.choice(candidates or clips)) if clips else None

    def research_found_clip(self) -> Clip | None:
        """Choose a cue announcing the first usable research sources."""
        clips = self._available("research_found", self._research_found_clips)
        candidates = [
            clip for clip in clips if clip["id"] != self.last_research_found_id
        ]
        return self._ready(self.rng.choice(candidates or clips)) if clips else None

    def research_loop(self) -> Clip | None:
        """Return the verified loop with its configured gain."""
        clips = self._available(
            "research_loop", [self._research_loop] if self._research_loop else []
        )
        return self._ready(self.rng.choice(clips)) if clips else None


def cached_research_loop(
    directory: str | Path,
    settings: LoopSettings | None,
    manifest: Mapping[str, object],
    voice_config: Mapping[str, object] | None = None,
) -> Clip | None:
    """Verify containment, checksum, format and optional voice fingerprint before accepting a loop."""
    from xupon.voice_interaction.speech_output.audio import (
        MAX_AUDIO_BYTES,
        validate_wav,
    )
    from xupon.voice_interaction.speech_output.ports import VoiceError

    if not settings or not settings["enabled"]:
        return None
    entry = manifest.get(settings["id"])
    if not isinstance(entry, dict):
        return None
    if "voice_fingerprint" in entry:
        if voice_config is None or entry["voice_fingerprint"] != fingerprint(
            voice_config, "research-humming-v1"
        ):
            return None
    try:
        directory = Path(directory).resolve()
        path = (directory / settings["file"]).resolve()
        if (
            not path.is_relative_to(directory)
            or not 0 < path.stat().st_size <= MAX_AUDIO_BYTES
        ):
            return None
        audio = path.read_bytes()
        if hashlib.sha256(audio).hexdigest() != entry.get("sha256"):
            return None
        validate_wav(audio)
    except (OSError, ValueError, VoiceError):
        return None
    return dict(
        id=settings["id"],
        label=settings["label"],
        path=path,
        gain=float(settings["gain"]),
        purpose="research_loop",
    )


def load_bank(
    load_voice_config: Callable[[], Mapping[str, object]],
    settings: WaitingSettings | None = None,
) -> WaitingAudioBank | None:
    """Build a bank from verified files. Missing or stale caches leave the optional bank unavailable."""
    from xupon.voice_interaction.speech_output.ports import VoiceError

    try:
        config = settings if settings is not None else load_settings()
        if not config["enabled"]:
            return None
        voice = load_voice_config()
        directory = Path(config["directory"])
        manifest = json.loads((directory / "manifest.json").read_text())
        clips = []
        for preset in config["presets"]:
            try:
                clip = cached_clip(directory, preset, manifest.get(preset["id"]), voice)
                if clip:
                    clips.append(clip)
            except VoiceError:
                continue
        loop = cached_research_loop(
            directory, config.get("research_loop"), manifest, voice
        )
        return (
            WaitingAudioBank(clips, config["delay_ms"] / 1000, research_loop=loop)
            if clips
            else None
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, VoiceError):
        return None
