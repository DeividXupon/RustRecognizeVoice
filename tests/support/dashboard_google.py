"""Provide a synthetic Google Cloud CLI and assert its packaged dashboard flow."""

import json
from collections.abc import Callable
from pathlib import Path
from unittest import TestCase


def configure_google_fixture(root: Path, env: dict[str, str]) -> None:
    """Simulate an unrelated CLI profile and a separate ADC login with two projects."""
    sdk_config = root / "separate-sdk-profile"
    sdk_config.mkdir()
    (sdk_config / "application_default_credentials.json").write_text("{}")
    env["CLOUDSDK_CONFIG"] = str(sdk_config)
    sdk = root / "gcloud"
    sdk.write_text(
        "#!/bin/sh\n"
        'if [ "$1 $2" = "projects list" ]; then\n'
        '  test "$CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE" = "$XUPON_ROOT/data/dashboard/google/application_default_credentials.json" || exit 1\n'
        '  printf \'%s\\n\' \'[{"projectId":"zulu-project","name":"Zulu"},'
        '{"projectId":"alpha-project","name":"Alpha"}]\'\n'
        "  exit 0\n"
        "fi\n"
        'printf "%s\n" "https://accounts.google.com/o/oauth2/auth?fixture"\n'
        'read -r code\n[ "$code" = "demo-code" ] || exit 1\n'
        """echo '{"type":"authorized_user"}' > "$CLOUDSDK_CONFIG/application_default_credentials.json"\n"""
    )
    sdk.chmod(0o755)
    env["PATH"] = str(root) + ":" + env["PATH"]


def check_google_connection(
    case: TestCase,
    root: Path,
    request: Callable[[str, dict[str, str] | None], tuple[int, bytes]],
) -> None:
    """Verify consent, cancelled login, saved credentials and project discovery."""
    case.assertEqual(request("/api/google/install", {})[0], 400)
    status, raw = request("/api/google/install", {"consent": "yes"})
    case.assertEqual(status, 200, raw)
    case.assertEqual(json.loads(raw)["status"], "ready")
    case.assertEqual(
        json.loads(request("/api/google/install", None)[1])["status"], "ready"
    )
    case.assertFalse((root / ".runtime/google-cloud-cli").exists())
    first = json.loads(request("/api/google/start", {})[1])
    case.assertEqual(request("/api/google/cancel", {"flow": first["flow"]})[0], 200)
    stale = request("/api/google/finish", {"flow": first["flow"], "code": "demo-code"})
    case.assertEqual(json.loads(stale[1])["error"], "google_expired")
    second = json.loads(request("/api/google/start", {})[1])
    case.assertEqual(
        request("/api/google/finish", {"flow": second["flow"], "code": "demo-code"})[0],
        200,
    )
    case.assertTrue(json.loads(request("/api/settings", None)[1])["google_configured"])
    case.assertEqual(
        json.loads(request("/api/google/projects", None)[1]),
        {
            "projects": [
                {"id": "alpha-project", "name": "Alpha"},
                {"id": "zulu-project", "name": "Zulu"},
            ]
        },
    )

    case.assertTrue(
        (root / "data/dashboard/google/application_default_credentials.json").is_file()
    )
