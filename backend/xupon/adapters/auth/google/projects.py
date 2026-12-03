"""Read the Google Cloud project catalog with the dashboard's selected ADC."""

import json
import os
import subprocess
import tempfile
from typing import TypedDict

from xupon.adapters.auth.google.paths import credential_path
from xupon.adapters.auth.google.sdk import GoogleSdk
from xupon.storage.provider_details import ProviderFailure, payload_details


class CloudProject(TypedDict):
    """A project ID and display name suitable for the dashboard picker."""

    id: str
    name: str


def projects(sdk: GoogleSdk) -> list[CloudProject]:
    """List active projects using only the selected ADC and an isolated SDK profile."""
    credentials = credential_path()
    if not credentials.is_file():
        return []
    invocation = sdk.invocation()
    if invocation is None:
        raise ProviderFailure({"reason": "google_cli_missing"})
    command, python = invocation
    # The admin dispatcher waits for this command. Bound the network wait and
    # isolate the listing from any active gcloud account or overrides.
    with tempfile.TemporaryDirectory() as profile:
        try:
            result = subprocess.run(
                [
                    *command,
                    "projects",
                    "list",
                    "--format=json(projectId,name)",
                    "--quiet",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
                check=False,
                env={
                    **{
                        key: value
                        for key, value in os.environ.items()
                        if not key.startswith("CLOUDSDK_")
                    },
                    **python,
                    "CLOUDSDK_CONFIG": profile,
                    "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE": str(
                        credentials.resolve()
                    ),
                    "CLOUDSDK_CORE_DISABLE_PROMPTS": "true",
                },
            )
        except subprocess.TimeoutExpired as error:
            raise ProviderFailure(
                {
                    "reason": "google_projects_timeout",
                    **payload_details(error.stderr or b""),
                }
            ) from error
    if result.returncode:
        raise ProviderFailure(
            {
                "reason": "google_projects_command_failed",
                **payload_details(result.stderr or result.stdout),
            }
        )
    try:
        rows = json.loads(result.stdout)
    except ValueError as error:
        raise ProviderFailure({"reason": "google_projects_invalid_response"}) from error
    if not isinstance(rows, list):
        raise ProviderFailure({"reason": "google_projects_invalid_response"})
    entries: dict[str, CloudProject] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        project_id, name = row.get("projectId"), row.get("name")
        if isinstance(project_id, str) and project_id:
            entries[project_id] = {
                "id": project_id,
                "name": name if isinstance(name, str) and name else project_id,
            }
    return sorted(
        entries.values(), key=lambda entry: (entry["name"].casefold(), entry["id"])
    )
