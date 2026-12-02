"""Project sensitive fields out of durable request records."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from xupon.storage.configuration import provider_key_paths, read_profile
from xupon.storage.database import Database
from xupon.storage.provider_details import REDACTED, payload_details

_PRIVATE_KEYS = {
    "authorization",
    "authorized_call",
    "challenge_key",
    "credentials",
    "grant",
    "notification_topic",
    "passphrase",
    "private_headers",
    "request_headers",
    "secret_verifier",
    "signed_token",
}
_CREDENTIAL_ENV = re.compile(
    r"(?:^|_)(?:API_KEY|ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET)$"
)
_SPOKEN_SECRET = re.compile(
    r"(?:^|[.!?]\s*)(?:(?:a|o|the)\s+)?"
    r"(?:(?:minh[ao]|noss[ao]|my|our)\s+)?"
    r"(?:senha|frase secreta|chave(?: de)? api|token de acesso|"
    r"password|passphrase|secret phrase|api key|access token)"
    r"\s+(?:é|eh|is|equals)\s+\S",
    re.IGNORECASE,
)


def credential_values(database: Database | None) -> tuple[str, ...]:
    """Read small configured credentials for redacting their literal appearances."""
    values = [
        value.strip()
        for key, value in os.environ.items()
        if _CREDENTIAL_ENV.search(key)
    ]
    paths: list[Path] = []
    voice_path: object = os.getenv("ELEVENLABS_API_KEY_FILE")
    if database is not None:
        paths.extend(database.root / path for path in provider_key_paths().values())
        if voice_path is None:
            with database.connect(readonly=True) as conn:
                voice_path = read_profile(conn, database, "tts").get("api_key_file")
    if isinstance(voice_path, str) and voice_path:
        paths.append(
            (database.root if database else Path.cwd()) / Path(voice_path).expanduser()
        )
    for path in paths:
        try:
            with path.open(encoding="utf-8") as stream:
                key = stream.read(4097).strip()
        except (OSError, UnicodeError):
            continue
        if 0 < len(key) <= 4096:
            values.append(key)
    return tuple(dict.fromkeys(value for value in values if len(value) >= 6))


def private_topics(conn: sqlite3.Connection) -> tuple[str, ...]:
    """Read current subscription topics so their spoken copies can be removed."""
    return tuple(
        row[0]
        for row in conn.execute("SELECT topic FROM notification_subscriptions")
        if row[0]
    )


def _without_private_fields(value: object, topics: tuple[str, ...]) -> object:
    """Drop proof and transport fields before general credential masking."""
    if isinstance(value, Mapping):
        return {
            key: _without_private_fields(child, topics)
            for key, child in value.items()
            if isinstance(key, str) and key.casefold() not in _PRIVATE_KEYS
        }
    if isinstance(value, list | tuple):
        return [_without_private_fields(child, topics) for child in value]
    if isinstance(value, str) and (
        _SPOKEN_SECRET.search(value) or any(topic in value for topic in topics)
    ):
        return REDACTED
    return value


def protect_payload(
    payload: Mapping[str, object],
    credentials: tuple[str, ...],
    topics: tuple[str, ...] = (),
) -> dict[str, object]:
    """Redact known credentials and bound model or journal data using the diagnostic byte limit."""
    raw = json.dumps(
        _without_private_fields(payload, topics), allow_nan=False, ensure_ascii=False
    )
    sanitized = payload_details(raw, credentials=credentials)
    body = sanitized.get("body")
    if sanitized.get("truncated") or not isinstance(body, dict):
        return {"truncated": True}
    return cast(dict[str, object], body)
