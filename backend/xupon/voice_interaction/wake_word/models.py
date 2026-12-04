"""Resolve the installation's bundled and uploaded wake-word classifiers."""

import re
from dataclasses import dataclass, replace
from pathlib import Path

DEFAULT_MODEL = "xupon"
DEFAULT_XUPON_THRESHOLD = 0.75
CUSTOM_THRESHOLD = 0.5
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
UPLOAD_DIRECTORY = Path("data/wake-models")
_BUNDLED = Path(__file__).resolve().parents[2] / "assets/wake"
_BUILT_INS = {
    DEFAULT_MODEL: ("Xupon", "xupon.onnx", DEFAULT_XUPON_THRESHOLD),
    "hey-jarvis": ("Hey Jarvis", "hey_jarvis_v0.1.onnx", 0.5),
}


@dataclass(frozen=True)
class Classifier:
    """A display name, configured score threshold and installation-local model path."""

    name: str
    threshold: float
    path: Path


def classifier_path(root: Path, ident: str) -> Path:
    """Store uploaded models by content digest so filenames never control host paths."""
    return root / UPLOAD_DIRECTORY / f"{ident}.onnx"


def custom_names(values: dict[str, object]) -> dict[str, str]:
    """Read custom entries with valid content identifiers from saved settings."""
    entries = values.get("models")
    if not isinstance(entries, dict):
        return {}
    return {
        ident: name
        for ident, name in entries.items()
        if isinstance(ident, str)
        and re.fullmatch(r"[0-9a-f]{64}", ident)
        and isinstance(name, str)
    }


def catalog(root: Path, values: dict[str, object]) -> dict[str, Classifier]:
    """List the available selections while honoring existing local built-in replacements."""
    models = {}
    for ident, (name, filename, threshold) in _BUILT_INS.items():
        local = root / "models" / filename
        models[ident] = Classifier(
            name, threshold, local if local.is_file() else _BUNDLED / filename
        )
    for ident, name in custom_names(values).items():
        models[ident] = Classifier(name, CUSTOM_THRESHOLD, classifier_path(root, ident))
    for ident, threshold in thresholds(values).items():
        if ident in models:
            models[ident] = replace(models[ident], threshold=threshold)
    return models


def thresholds(values: dict[str, object]) -> dict[str, float]:
    """Read saved per-model thresholds and ignore invalid overrides."""
    entries = values.get("wake_thresholds")
    if not isinstance(entries, dict):
        return {}
    return {
        ident: float(threshold)
        for ident, threshold in entries.items()
        if isinstance(ident, str)
        and type(threshold) in (int, float)
        and 0 < threshold <= 1
    }


def active_id(values: dict[str, object], models: dict[str, Classifier]) -> str:
    """Default to Xupon for a fresh installation or an unknown saved identifier."""
    ident = values.get("wake_model_id")
    return ident if isinstance(ident, str) and ident in models else DEFAULT_MODEL
