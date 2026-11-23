"""Banco local de falas de espera. A execução do painel nunca gera esses WAVs."""

import hashlib
import json
import math
from pathlib import Path
import random
import re


def fingerprint(config, script):
    profile = {key: config[key] for key in (
        "provider", "voice_id", "model", "language_code", "stability", "base_direction")}
    return hashlib.sha256(json.dumps([profile, script], sort_keys=True).encode()).hexdigest()


def load_settings(path="config/waiting-audio.json"):
    config = json.loads(Path(path).read_text())
    if (type(config["enabled"]) is not bool
            or type(config["delay_ms"]) is not int or not 0 <= config["delay_ms"] <= 10000
            or not isinstance(config["directory"], str) or not config["directory"].strip()
            or not isinstance(config["presets"], list)):
        raise ValueError("Configuração de áudios de espera inválida.")
    ids = set()
    for preset in config["presets"]:
        if (not re.fullmatch(r"[a-z0-9-]{1,80}", preset["id"]) or preset["id"] in ids
                or not isinstance(preset["label"], str) or not preset["label"].strip()
                or not isinstance(preset["script"], str) or not 1 <= len(preset["script"].strip()) <= 600
                or preset.get("purpose", "waiting") not in ("waiting", "research", "research_found", "listening", "farewell")
                or (preset.get("purpose") == "farewell" and preset.get("outcome", "answered") not in ("answered", "incomplete"))
                or type(preset.get("weight", 1)) is not int or not 1 <= preset.get("weight", 1) <= 10):
            raise ValueError("Roteiro de áudio de espera inválido.")
        ids.add(preset["id"])
    loop = config.get("research_loop")
    if loop is not None:
        if (not isinstance(loop, dict) or type(loop.get("enabled")) is not bool
                or not isinstance(loop.get("id"), str)
                or not re.fullmatch(r"[a-z0-9-]{1,80}", loop["id"])
                or loop["id"] in ids
                or not isinstance(loop.get("label"), str) or not loop["label"].strip()
                or not isinstance(loop.get("file"), str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,100}\.wav", loop["file"])
                or type(loop.get("gain")) not in (int, float)
                or not math.isfinite(loop["gain"]) or not 0 < loop["gain"] <= 1):
            raise ValueError("Configuração do som de pesquisa inválida; confira arquivo e volume (0 < gain <= 1).")
    return config


def cached_clip(directory, preset, entry, voice_config):
    from tts import validate_wav
    if not entry or entry.get("fingerprint") != fingerprint(voice_config, preset["script"]):
        return None
    path = Path(directory) / (preset["id"] + ".wav")
    try:
        audio = path.read_bytes()
        if hashlib.sha256(audio).hexdigest() != entry.get("sha256"):
            return None
        validate_wav(audio)
    except (OSError, ValueError):
        return None
    clip = dict(id=preset["id"], label=preset["label"], path=path.resolve(),
                purpose=preset.get("purpose", "waiting"))
    if clip["purpose"] == "farewell":
        clip["weight"] = preset.get("weight", 1)
        clip["outcome"] = preset.get("outcome", "answered")
    return clip


class WaitingAudioBank:
    def __init__(self, clips, delay_s=1.0, rng=None, research_loop=None):
        self.clips = [clip for clip in clips if clip.get("purpose", "waiting") == "waiting"]
        self._research_clips = [clip for clip in clips if clip.get("purpose") == "research"]
        self._research_found_clips = [clip for clip in clips if clip.get("purpose") == "research_found"]
        self._listening_clips = [clip for clip in clips if clip.get("purpose") == "listening"]
        self._farewell_clips = [clip for clip in clips if clip.get("purpose") == "farewell"]
        self._research_loop = research_loop
        self.delay_s = delay_s
        self.rng = rng or random.SystemRandom()
        self.last_id = None
        self.last_research_id = None
        self.last_research_found_id = None
        self.last_listening_id = None
        self.last_farewell_id = None
        self.last_farewell_ids = {"answered": None, "incomplete": None}

    def farewell_clip(self, kind="answered"):
        if kind not in self.last_farewell_ids:
            return None
        group = [clip for clip in self._farewell_clips if clip.get("outcome", "answered") == kind]
        candidates = [clip for clip in group if clip["id"] != self.last_farewell_ids[kind]]
        candidates = candidates or group
        return self.rng.choices(candidates, weights=[c.get("weight", 1) for c in candidates], k=1)[0] if candidates else None

    def listening_clip(self):
        candidates = [clip for clip in self._listening_clips if clip["id"] != self.last_listening_id]
        return self.rng.choice(candidates or self._listening_clips) if self._listening_clips else None

    def choose(self):
        candidates = [clip for clip in self.clips if clip["id"] != self.last_id]
        return self.rng.choice(candidates or self.clips) if self.clips else None

    def played(self, clip):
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

    def research_clip(self):
        candidates = [clip for clip in self._research_clips if clip["id"] != self.last_research_id]
        return self.rng.choice(candidates or self._research_clips) if self._research_clips else None

    def research_found_clip(self):
        candidates = [clip for clip in self._research_found_clips
                      if clip["id"] != self.last_research_found_id]
        return self.rng.choice(candidates or self._research_found_clips) if self._research_found_clips else None

    def research_loop(self):
        return self._research_loop


def cached_research_loop(directory, settings, manifest, voice_config=None):
    """Valida o efeito local e a voz de um cantarolar pré-misturado, sem rede."""
    from tts import MAX_AUDIO_BYTES, VoiceError, validate_wav
    if not settings or not settings["enabled"]:
        return None
    entry = manifest.get(settings["id"])
    if not isinstance(entry, dict):
        return None
    if "voice_fingerprint" in entry:
        if (voice_config is None
                or entry["voice_fingerprint"] != fingerprint(voice_config, "research-humming-v1")):
            return None
    try:
        directory = Path(directory).resolve()
        path = (directory / settings["file"]).resolve()
        if not path.is_relative_to(directory) or not 0 < path.stat().st_size <= MAX_AUDIO_BYTES:
            return None
        audio = path.read_bytes()
        if hashlib.sha256(audio).hexdigest() != entry.get("sha256"):
            return None
        validate_wav(audio)
    except (OSError, ValueError, VoiceError):
        return None
    return dict(id=settings["id"], label=settings["label"], path=path,
                gain=float(settings["gain"]), purpose="research_loop")


def load_bank():
    from tts import load_voice_config, VoiceError
    try:
        config = load_settings()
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
        loop = cached_research_loop(directory, config.get("research_loop"), manifest, voice)
        return WaitingAudioBank(clips, config["delay_ms"] / 1000, research_loop=loop) if clips else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, VoiceError):
        return None
