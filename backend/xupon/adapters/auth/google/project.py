"""Resolve the Google Cloud project selected for this installation."""

import json
import os
import re
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.storage.configuration import profile as stored_profile


def resolve_project(explicit: str | None = None) -> str:
    """Resolve the explicit or configured Google project and reject unusable identifiers."""
    project: object = explicit or os.environ.get("GOOGLE_CLOUD_PROJECT")
    config = Path(os.environ.get("XUPON_ROOT", ".")) / "config/cloud.json"
    if not project:
        stored = stored_profile("cloud")
        if stored is not None:
            project = stored.get("project_id")
        elif config.is_file():
            project = json.loads(config.read_text()).get("project_id")
    if not isinstance(project, str) or not re.fullmatch(
        r"(?:[a-z][a-z0-9-]{4,61}[a-z0-9]|[0-9]+)", project
    ):
        raise RuntimeError(localized("project.set_the_project_in_config_cloud"))
    return project
