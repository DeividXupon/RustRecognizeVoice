"""Validate the listening-window and buffering settings consumed by voice turns."""

import json
import os
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from xupon.bootstrap.regional import message as localized
from xupon.conversation.memory import DEFAULT_CONTEXT_MINUTES
from xupon.storage.configuration import DEFAULT_MAX_REPLANS, MAX_REPLANS
from xupon.storage.configuration import profile as stored_profile


class PipelineConfig(TypedDict):
    """Durations use the units in the field name. The queue limit counts PCM chunks."""

    followup_seconds: int
    hesitation_seconds: NotRequired[int]
    conversation_initial_minutes: NotRequired[int]
    conversation_extension_minutes: NotRequired[int]
    max_replans: NotRequired[int]
    audio_queue_chunks: int
    metrics_file: str
    conversation_file: NotRequired[str]


def load_config() -> PipelineConfig:
    """Validate durations, queue bounds and persistence paths before opening audio."""
    config = stored_profile("pipeline")
    if config is None:
        config = json.loads(Path("config/pipeline.json").read_text())
    assert config is not None
    config.setdefault("metrics_file", os.devnull)
    config.setdefault("followup_seconds", 10)
    config.setdefault("audio_queue_chunks", 40)
    config.setdefault("conversation_initial_minutes", DEFAULT_CONTEXT_MINUTES)
    config.setdefault("conversation_extension_minutes", DEFAULT_CONTEXT_MINUTES)
    config.setdefault("max_replans", DEFAULT_MAX_REPLANS)
    config.setdefault("conversation_file", "data/conversation.json")
    config.setdefault("hesitation_seconds", 8)
    for key, lower, upper in (
        ("followup_seconds", 1, 60),
        ("hesitation_seconds", 4, 15),
        ("conversation_initial_minutes", 1, 1440),
        ("conversation_extension_minutes", 1, 1440),
        ("max_replans", 0, MAX_REPLANS),
        ("audio_queue_chunks", 2, 100),
    ):
        value = config[key]
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(localized("pipeline.check_config_pipeline_json") + key)
    for key in ("metrics_file", "conversation_file"):
        value = config[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(localized("pipeline.check_config_pipeline_json") + key)
    return cast(PipelineConfig, config)
