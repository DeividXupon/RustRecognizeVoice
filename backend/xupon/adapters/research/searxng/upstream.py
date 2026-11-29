"""Locate the pinned upstream SearXNG installation owned by Xupon."""

import json
import os
import secrets
from pathlib import Path

SOURCE_URL = "https://github.com/searxng/searxng.git"
SOURCE_REVISION = "d96f0ec9bbb8555bd379334a4adcbd1dc06575d5"
WORKER = Path(__file__).with_name("worker.py")
SEARCH_ENGINES = ("mwmbl", "yahoo", "wikipedia")
CHILD_ENV = (
    "HOME",
    "PATH",
    "LANG",
    "LC_ALL",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
)


def managed_directory(root: Path) -> Path:
    """Keep incompatible dependency versions in separate private runtime directories."""
    return root.resolve() / ".runtime" / "searxng-managed" / SOURCE_REVISION


def child_environment(installation: Path, directory: Path) -> dict[str, str]:
    """Write a private ephemeral configuration and pass only runtime settings to the child."""
    settings = directory / "settings.yml"
    settings.write_text(
        json.dumps(
            {
                "use_default_settings": {"engines": {"keep_only": SEARCH_ENGINES}},
                "general": {
                    "contact_url": "https://github.com/DeividXupon/RustRecognizeVoice/issues"
                },
                "search": {"formats": ["json"]},
                "server": {
                    "secret_key": secrets.token_hex(32),
                    "limiter": False,
                    "public_instance": False,
                },
                "engines": [
                    {"name": engine, "disabled": False} for engine in SEARCH_ENGINES
                ],
            }
        ),
        encoding="utf-8",
    )
    env = {key: os.environ[key] for key in CHILD_ENV if key in os.environ}
    env.update(
        PYTHONPATH=str(installation / "source"),
        PYTHONIOENCODING="utf-8",
        SEARXNG_SETTINGS_PATH=str(settings),
        TMPDIR=str(directory),
    )
    return env
