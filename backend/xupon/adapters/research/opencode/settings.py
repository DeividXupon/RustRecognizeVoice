"""Validated OpenCode launch settings and the durable identity of an owned session."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from xupon.bootstrap.regional import message as localized
from xupon.features.research.errors import ResearchError

MODEL = "opencode/glm-5.3-flash"


class ResearchSettings(TypedDict):
    """Time budgets are in seconds. Only the worker's session directory is persistent."""

    enabled: bool
    model: str
    timeout_seconds: int
    startup_timeout_seconds: int
    max_steps: int
    credentials_file: str | None
    session_directory: str
    prefer_free: bool
    free_attempt_seconds: int
    fallback_reserve_seconds: int


class SessionRecord(TypedDict):
    """A pending message ID allows rollback of an interrupted persistent attempt."""

    version: int
    conversation_id: str
    session_id: str
    pending_message: str | None


class ServerConfig(TypedDict):
    """OpenCode launch settings shared by the research and media subprocesses."""

    model: str
    small_model: str
    default_agent: str
    share: str
    snapshot: bool
    plugin: list[str]
    instructions: list[str]
    compaction: dict[str, bool]
    mcp: dict[str, object]
    lsp: bool
    formatter: bool
    permission: Mapping[str, object]
    agent: dict[str, dict[str, object]]
    skills: NotRequired[dict[str, list[str]]]


class RequestOptions(TypedDict, total=False):
    """The JSON body and flat query parameters accepted by the owned OpenCode API."""

    json: object
    params: Mapping[str, str | int]


def load_settings(path: str | Path = "config/research.json") -> ResearchSettings:
    """Merge local settings with defaults and validate time budgets, model choice and session directory."""
    defaults = dict(enabled=True, model=MODEL, timeout_seconds=120,
                    startup_timeout_seconds=25, max_steps=6, credentials_file=None,
                    session_directory="data/opencode-research",
                    prefer_free=True, free_attempt_seconds=18, fallback_reserve_seconds=30)
    file = Path(path)
    try:
        config = {**defaults, **json.loads(file.read_text())} if file.is_file() else defaults
        if (type(config["enabled"]) is not bool or type(config["prefer_free"]) is not bool
                or config["model"] != MODEL
                or not isinstance(config["session_directory"], str)
                or not 1 <= len(config["session_directory"].strip()) <= 4096
                or (config["credentials_file"] is not None
                    and (not isinstance(config["credentials_file"], str)
                         or not 1 <= len(config["credentials_file"].strip()) <= 4096))
                or any(type(value := config[k]) is not int or not low <= value <= high
                       for k, low, high in (("timeout_seconds", 10, 120),
                                            ("startup_timeout_seconds", 5, 60),
                                            ("max_steps", 2, 10),
                                            ("free_attempt_seconds", 1, 60),
                                            ("fallback_reserve_seconds", 5, 60)))):
            raise ValueError()
        return cast(ResearchSettings, config)
    except (OSError, ValueError, TypeError, KeyError):
        raise ResearchError(localized("client.invalid_research_configuration_check_config_research")) from None
