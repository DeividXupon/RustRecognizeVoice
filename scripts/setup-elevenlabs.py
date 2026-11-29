#!/usr/bin/env python3
"""Store a local ElevenLabs key or check voice access without synthesizing audio."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import tempfile
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import requests  # noqa: E402
from xupon.adapters.auth.elevenlabs.credentials import load_api_key, validate_api_key  # noqa: E402
from xupon.adapters.tts.elevenlabs.voice import elevenlabs_error, load_voice_config  # noqa: E402
from xupon.storage.database import select_existing  # noqa: E402
from xupon.voice_interaction.speech_output.ports import VoiceError  # noqa: E402


def main() -> None:
    """Verify that the configured credential can access the selected voice, without printing its secret."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Check the current key and voice access."
    )
    args = parser.parse_args()
    os.chdir(Path(os.environ.get("XUPON_ROOT") or ROOT).resolve())
    select_existing(Path.cwd())
    config = load_voice_config()
    if args.check:
        key = load_api_key(config)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = validate_api_key(
                    getpass.getpass("ElevenLabs key (hidden input): ")
                )
            except getpass.GetPassWarning as error:
                raise VoiceError(
                    "Run this command in an interactive terminal to enter a hidden key."
                ) from error
    try:
        with requests.get(
            "https://api.elevenlabs.io/v1/voices/" + config["voice_id"],
            headers={"xi-api-key": key},
            timeout=(5, 15),
            allow_redirects=False,
        ) as response:
            if response.status_code in (401, 403):
                raise VoiceError(
                    "Check the key and grant Voices: Read to verify the voice and Text to Speech: Access for synthesis."
                )
            if response.status_code != 200:
                raise VoiceError(elevenlabs_error(response.status_code))
            if response.json().get("voice_id") != config["voice_id"]:
                raise VoiceError(
                    "ElevenLabs returned a different voice from the configured voice ID."
                )
    except requests.RequestException as error:
        raise VoiceError("Could not reach ElevenLabs to verify the voice.") from error
    except (ValueError, AttributeError) as error:
        raise VoiceError("ElevenLabs returned an invalid voice response.") from error
    if not args.check:
        destination = Path(config["api_key_file"]).expanduser()
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=destination.parent, delete=False
            ) as output:
                temporary = Path(output.name)
                os.fchmod(output.fileno(), 0o600)
                output.write(key + "\n")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        print("Key saved with mode 600 at " + str(destination))
        if "ELEVENLABS_API_KEY" in os.environ:
            print("ELEVENLABS_API_KEY takes precedence over the saved file.")
    print(
        "Verified access to voice "
        + config["voice_id"]
        + ". The check did not synthesize audio."
    )


if __name__ == "__main__":
    try:
        main()
    except (VoiceError, OSError, EOFError, KeyboardInterrupt) as error:
        print(
            str(error)
            if isinstance(error, VoiceError)
            else "Could not complete local setup.",
            file=sys.stderr,
        )
        raise SystemExit(1)
