"""Resolve the active Google project and query the local gcloud installation."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.storage.configuration import profile as stored_profile


def gcloud(*arguments: str) -> str:
    """Run a bounded, noninteractive CLI command and return its trimmed stdout."""
    executable = shutil.which("gcloud")
    if not executable:
        local = Path.home() / ".local/bin/gcloud"
        if local.is_file():
            executable = str(local)
    if not executable:
        raise RuntimeError(localized("credentials.install_gcloud_and_run_gcloud_auth"))
    try:
        result = subprocess.run(
            [executable, *arguments, "--quiet"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(
            localized("project.gcloud_did_not_respond_check_your")
        ) from error
    if result.returncode:
        # CLI stderr may contain tokens or authorization URLs. Publish only the local diagnostic.
        raise RuntimeError(
            localized("project.google_cloud_authentication_failed_run_gcloud")
        )
    return result.stdout.strip()


def resolve_project(explicit: str | None = None) -> str:
    """Resolve the explicit or configured Google project and reject unusable identifiers."""
    project: object = explicit or os.environ.get("GOOGLE_CLOUD_PROJECT")
    config = Path("config/cloud.json")
    if not project:
        stored = stored_profile("cloud")
        if stored is not None:
            project = stored.get("project_id")
        elif config.is_file():
            project = json.loads(config.read_text()).get("project_id")
    if not project:
        project = gcloud("config", "get-value", "project")
    if not isinstance(project, str) or not re.fullmatch(
        r"(?:[a-z][a-z0-9-]{4,61}[a-z0-9]|[0-9]+)", project
    ):
        raise RuntimeError(localized("project.set_the_project_in_config_cloud"))
    return project
