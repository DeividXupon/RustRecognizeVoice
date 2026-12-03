"""Provision the Piper engine and a pinned public voice on first use."""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from filelock import FileLock

from xupon.bootstrap.regional import message
from xupon.storage.provider_details import (
    ProviderFailure,
    payload_details,
    read_sync_error_response,
)
from xupon.voice_interaction.speech_output.ports import VoiceError

PIPER_PACKAGE = "piper-tts[http]==1.8.0"
VOICES_REVISION = "661e39caff61dcfcbbd2178a7c2dd0144b858b0e"
MODEL_SHA256 = {
    "pt_BR-cadu-medium": "765f0809a6ea9035d4a6d0d008dbf8876e68b2dd32029312672fa8f405bdb535",
    "pt_BR-edresson-low": "de4cecee38b30bb1a6378a337af605d59f0c377df702c6a6752870db8991cd84",
    "pt_BR-faber-medium": "858555e3a064209c57088fe6bd70c4c3dc54d03eaa00c45d5ecaf43a33f95aa7",
    "pt_BR-jeff-medium": "3a6f4c46355813c2b7bbc4d16b6d13d60ed72074b952a393baace82a7d0c94b5",
}
# A first install can take several minutes on a Pi or a slow connection.
INSTALL_TIMEOUT_S = 480


def engine_python(root: Path) -> Path:
    """Locate the separate Piper interpreter on the current platform."""
    return (
        root
        / ".runtime/piper"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )


def voice_files(model: Path) -> tuple[Path, Path]:
    """Return the model and the metadata Piper loads alongside it."""
    return model, Path(f"{model}.json")


def _install_command(root: Path, command: list[str]) -> None:
    """Keep installation output off the worker wire and capture failure diagnostics."""
    result = subprocess.run(
        command,
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=INSTALL_TIMEOUT_S,
        check=False,
        env={**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"},
    )
    if result.returncode:
        raise ProviderFailure(
            {"reason": "piper_install_command_failed", **payload_details(result.stdout)}
        )


def _download_voice(model: Path, voice: str) -> None:
    """Verify the weight digest and publish both files after a complete download."""
    language, speaker, quality = voice.split("-")
    url = (
        f"https://huggingface.co/rhasspy/piper-voices/resolve/{VOICES_REVISION}"
        f"/{language.split('_')[0]}/{language}/{speaker}/{quality}"
    )
    model.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=model.parent) as stage,
        httpx.Client(follow_redirects=True, timeout=30) as client,
    ):
        for destination in reversed(voice_files(model)):
            temporary = Path(stage) / destination.name
            digest = hashlib.sha256()
            with (
                client.stream("GET", f"{url}/{destination.name}") as response,
                temporary.open("wb") as output,
            ):
                if not response.is_success:
                    raise ProviderFailure(
                        {"reason": "http_error", **read_sync_error_response(response)}
                    )
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    output.write(chunk)
            if destination == model and digest.hexdigest() != MODEL_SHA256[voice]:
                raise ProviderFailure({"reason": "piper_voice_checksum_mismatch"})
        for destination in reversed(voice_files(model)):
            (Path(stage) / destination.name).replace(destination)


def ensure_installed(root: Path, model: Path, voice: str | None) -> Path:
    """Reuse a complete installation and let a later startup retry partial work."""
    python = engine_python(root)
    environment = root / ".runtime/piper"
    pending = environment / ".xupon-installing"
    if voice is None and not all(path.is_file() for path in voice_files(model)):
        raise VoiceError(message("tts.piper_override_missing"))
    try:
        environment.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(
            str(environment.parent / "piper-install.lock"), timeout=INSTALL_TIMEOUT_S
        ):
            if pending.is_file() or not python.is_file():
                environment.mkdir(exist_ok=True)
                pending.touch()
                _install_command(root, [sys.executable, "-m", "venv", str(environment)])
                _install_command(
                    root, [str(python), "-m", "pip", "install", PIPER_PACKAGE]
                )
                pending.unlink()
            if voice is not None and not all(
                path.is_file() for path in voice_files(model)
            ):
                _download_voice(model, voice)
    except subprocess.TimeoutExpired as error:
        raise VoiceError(message("tts.piper_install_failed")) from ProviderFailure(
            {"reason": "piper_install_timeout", **payload_details(error.output or b"")}
        )
    except (httpx.HTTPError, OSError, ProviderFailure) as error:
        raise VoiceError(message("tts.piper_install_failed")) from error
    return python
