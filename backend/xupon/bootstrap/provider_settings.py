"""Resolve independent provider, model and failover choices for the worker."""

import os
import json
from pathlib import Path
from collections.abc import Mapping
from dataclasses import dataclass, field
from xupon.storage import claude_settings, openai_settings
from xupon.storage.fallbacks import load_fallbacks
from xupon.storage.configuration import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_ROUTER_MODEL,
    DEFAULT_GROQ_ROUTER_MODEL,
    DEFAULT_KILO_MODEL,
    DEFAULT_KILO_ROUTER_MODEL,
    DEFAULT_OPENROUTER_ROUTER_MODEL,
)
from xupon.storage.configuration import profile as stored_profile


@dataclass(frozen=True)
class ProviderSettings:
    """Provider names for each replaceable capability, resolved before opening a device."""

    stt: str = "elevenlabs"
    llm: str = "gemini"
    tts: str = "elevenlabs"
    router: str = "gemini"
    router_model: str = DEFAULT_GEMINI_ROUTER_MODEL
    speaker_identification: str = "elevenlabs"
    kilo_model: str = DEFAULT_KILO_MODEL
    kilo_router_model: str = DEFAULT_KILO_ROUTER_MODEL
    groq_router_model: str = DEFAULT_GROQ_ROUTER_MODEL
    openrouter_router_model: str = DEFAULT_OPENROUTER_ROUTER_MODEL
    gemini_model: str = DEFAULT_GEMINI_MODEL

    fallbacks: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    openai_model: str = openai_settings.TEXT_MODEL
    openai_router_model: str = openai_settings.ROUTER_MODEL
    openai_stt_model: str = openai_settings.TRANSCRIBE_MODEL
    openai_tts_model: str = openai_settings.SPEECH_MODEL
    openai_voice: str = openai_settings.VOICE

    claude_model: str = claude_settings.TEXT_MODEL
    claude_router_model: str = claude_settings.ROUTER_MODEL

    def chain(self, capability: str, primary: str) -> tuple[str, ...]:
        """Start each operation with the effective primary, including environment overrides."""
        return (
            primary,
            *(name for name in self.fallbacks.get(capability, ()) if name != primary),
        )

    @classmethod
    def load(
        cls, directory: Path | None = None, env: Mapping[str, str] | None = None
    ) -> "ProviderSettings":
        """Read capability names from local configuration and environment overrides."""
        env = os.environ if env is None else env
        path = (
            directory or Path(env.get("XUPON_CONFIG_DIR", "config"))
        ) / "providers.json"
        profile: object = stored_profile("providers") if directory is None else None
        if profile is None:
            profile = (
                json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}
            )
        if not isinstance(profile, dict):
            raise ValueError("providers.json must contain an object")
        defaults = cls()

        def read(capability: str, fallback: str) -> str:
            """Resolve one configured provider name using its capability-specific fallback."""
            value = env.get(
                f"XUPON_{capability.upper()}_PROVIDER",
                profile.get(capability, fallback),
            )
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid {capability} provider")
            return value.strip()

        model = env.get(
            "XUPON_ROUTER_MODEL", profile.get("router_model", defaults.router_model)
        )
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Invalid intent router model")

        def read_model(key: str, fallback: str, provider: str) -> str:
            """Resolve a nonempty model ID from the capability setting or its override."""
            value = env.get(f"XUPON_{key.upper()}", profile.get(key, fallback))
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid {provider} model for {key}")
            return value.strip()

        return cls(
            read("stt", defaults.stt),
            read("llm", defaults.llm),
            read("tts", defaults.tts),
            read("router", defaults.router),
            model.strip(),
            read("speaker_identification", defaults.speaker_identification),
            read_model("kilo_model", defaults.kilo_model, "Kilo Gateway"),
            read_model("kilo_router_model", defaults.kilo_router_model, "Kilo Gateway"),
            read_model("groq_router_model", defaults.groq_router_model, "Groq"),
            read_model(
                "openrouter_router_model",
                defaults.openrouter_router_model,
                "OpenRouter",
            ),
            read_model("gemini_model", defaults.gemini_model, "Gemini"),
            load_fallbacks(profile),
            claude_model=read_model("claude_model", defaults.claude_model, "Claude"),
            claude_router_model=read_model(
                "claude_router_model", defaults.claude_router_model, "Claude"
            ),
            openai_model=read_model("openai_model", defaults.openai_model, "OpenAI"),
            openai_router_model=read_model(
                "openai_router_model", defaults.openai_router_model, "OpenAI"
            ),
            openai_stt_model=read_model(
                "openai_stt_model", defaults.openai_stt_model, "OpenAI"
            ),
            openai_tts_model=read_model(
                "openai_tts_model", defaults.openai_tts_model, "OpenAI"
            ),
            openai_voice=read_model("openai_voice", defaults.openai_voice, "OpenAI"),
        )
