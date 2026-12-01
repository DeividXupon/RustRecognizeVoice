"""Ordered backup provider settings shared by the worker and dashboard."""

from collections.abc import Mapping

PROVIDER_OPTIONS = {
    "tts": ("elevenlabs", "piper", "openai"),
    "stt": ("elevenlabs", "google", "groq", "uncloseai", "openai"),
    "router": ("gemini", "kilo", "groq", "openrouter", "openai", "claude"),
    "llm": ("gemini", "kilo", "openai", "claude"),
    "speaker_identification": ("elevenlabs", "sherpa_onnx"),
}
FALLBACK_FIELDS = {name + "_fallbacks": name for name in PROVIDER_OPTIONS}


def parse_fallbacks(capability: str, value: object) -> tuple[str, ...]:
    """Accept only an ordered list of distinct installed provider identifiers."""
    if (
        not isinstance(value, list)
        or any(
            not isinstance(item, str) or item not in PROVIDER_OPTIONS[capability]
            for item in value
        )
        or len(set(value)) != len(value)
    ):
        raise ValueError("invalid_settings")
    return tuple(value)


def load_fallbacks(profile: Mapping[str, object]) -> dict[str, tuple[str, ...]]:
    """Load configured reserves, treating absent lists as an empty chain."""
    return {
        name: parse_fallbacks(name, profile[key])
        for key, name in FALLBACK_FIELDS.items()
        if key in profile
    }
