"""Shared configuration for the supported Piper voice choices."""

import os
from pathlib import Path

PIPER_VOICES = {
    "pt_BR-cadu-medium": "Cadu",
    "pt_BR-edresson-low": "Edresson",
    "pt_BR-faber-medium": "Faber",
    "pt_BR-jeff-medium": "Jeff",
}
DEFAULT_PIPER_VOICE = "pt_BR-cadu-medium"


def model_override() -> Path | None:
    """Read the operator's path to a preinstalled voice, if specified."""
    value = os.getenv("XUPON_PIPER_MODEL", "").strip()
    return Path(value) if value else None


def voice_override() -> str:
    """Read the operator's catalog voice override for an existing installation."""
    return os.getenv("XUPON_PIPER_VOICE", "").strip()


def voice_selection(configured: object) -> object:
    """Apply the shared precedence to stored settings and optional environment overrides."""
    return voice_override() or configured or DEFAULT_PIPER_VOICE
