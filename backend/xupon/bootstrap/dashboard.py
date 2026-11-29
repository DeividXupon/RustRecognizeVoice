"""Handle private JSON-lines administration requests from the Rust HTTP server."""

import json
import sys

from xupon.adapters.auth.elevenlabs.credentials import load_api_key, validate_api_key
from xupon.adapters.auth.google.login import GoogleLogin
from xupon.features.dashboard.settings import InputError, save, settings


def main() -> None:
    """Serialize configuration edits and keep SDK credentials outside of public responses."""
    login = GoogleLogin()
    try:
        for line in sys.stdin:
            result: dict[str, object] = {}
            try:
                route, body = json.loads(line)
                if not isinstance(body, dict):
                    raise InputError("invalid_settings")
                if route == "read":
                    result = settings(load_api_key)
                elif route == "save":
                    save(body, validate_api_key)
                elif route == "start":
                    result.update(login.start())
                elif route == "cancel":
                    login.cancel(body)
                elif route == "finish":
                    login.finish(body)
                else:
                    raise InputError("invalid_settings")
            except InputError as error:
                result = {"error": str(error)}
            except (ValueError, TypeError, KeyError):
                result = {"error": "invalid_settings"}
            except OSError:
                result = {"error": "save_failed"}
            print(json.dumps(result), flush=True)
    finally:
        login.close()


if __name__ == "__main__":
    main()
