"""Manage the loopback Piper server for the selected voice worker."""

import os
import re
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO
from pathlib import Path

import httpx

from xupon.adapters.tts.piper.install import ensure_installed
from xupon.bootstrap.regional import message
from xupon.storage.configuration import profile, read_object
from xupon.storage.piper_settings import PIPER_VOICES, model_override, voice_selection
from xupon.storage.provider_details import (
    ERROR_BODY_BYTES,
    ProviderFailure,
    payload_details,
)
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.speech_output.ports import VoiceError

HOST = "127.0.0.1"
START_TIMEOUT_S = 20.0

# The pipe closes even if the terminal has to kill the worker during startup or shutdown.
_OWNED_SERVER = """
import os
import runpy
import sys
import threading

def watch_owner():
    sys.stdin.buffer.read(1)
    os._exit(0)

threading.Thread(target=watch_owner, daemon=True).start()
runpy.run_module('piper.http_server', run_name='__main__', alter_sys=True)
"""


def server_port() -> int:
    """Resolve a validated port for both readiness checks and synthesis."""
    port = os.getenv("XUPON_PIPER_PORT", "").strip() or "5000"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise VoiceError(message("tts.piper_port"))
    return int(port)


def _voice_at(client: httpx.Client, port: int) -> str | None:
    """Confirm the local endpoint has loaded a Piper voice before accepting synthesis."""
    try:
        body: object = (
            client.get(f"http://{HOST}:{port}/info").raise_for_status().json()
        )
    except (httpx.HTTPError, ValueError):
        return None
    voice = body.get("voice") if isinstance(body, dict) else None
    name = voice.get("name") if isinstance(voice, dict) else None
    return name if isinstance(name, str) and name else None


def _configured_model(root: Path) -> tuple[Path, str | None]:
    """Resolve the explicitly installed override or a validated catalog selection."""
    override = model_override()
    if override:
        return root / override.expanduser(), None
    values = profile("tts")
    if values is None:
        values = read_object(root / "config/tts.json", optional=True)
    voice = voice_selection(values.get("piper_voice"))
    if not isinstance(voice, str) or voice not in PIPER_VOICES:
        raise VoiceError(message("tts.piper_invalid_voice"))
    return root / "models/piper" / f"{voice}.onnx", voice


def _free_port() -> int:
    """Use an available loopback port when the installation has no fixed port."""
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        return int(listener.getsockname()[1])


def _start(
    root: Path, port: int, python: Path, model: Path, logs: BinaryIO
) -> subprocess.Popen[bytes]:
    """Launch the installed engine and selected voice without inheriting the worker protocol."""
    try:
        return subprocess.Popen(
            [
                str(python),
                "-c",
                _OWNED_SERVER,
                "--host",
                HOST,
                "--port",
                str(port),
                "--model",
                str(model),
            ],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=logs,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        raise VoiceError(message("tts.piper_start_failed", port=port)) from error


def _wait_ready(
    client: httpx.Client, port: int, process: subprocess.Popen[bytes], logs: BinaryIO
) -> None:
    """Bound model startup and surface child exit before the worker reports readiness."""
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if (status := process.poll()) is not None:
            raise VoiceError(
                message("tts.piper_start_exited", port=port, status=status)
            ) from _startup_failure(logs, "piper_process_exited")
        if _voice_at(client, port):
            return
        time.sleep(0.1)
    raise VoiceError(
        message("tts.piper_start_failed", port=port)
    ) from _startup_failure(logs, "piper_readiness_timeout")


def _startup_failure(logs: BinaryIO, reason: str) -> ProviderFailure:
    """Attach a bounded tail of the process diagnostics to a startup failure."""
    size = logs.seek(0, os.SEEK_END)
    logs.seek(max(0, size - ERROR_BODY_BYTES))
    return ProviderFailure(
        {
            "reason": reason,
            **payload_details(
                logs.read(ERROR_BODY_BYTES), truncated=size > ERROR_BODY_BYTES
            ),
        }
    )


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Close the lifetime pipe and reap only the child started by this worker."""
    if process.stdin is not None:
        process.stdin.close()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def piper_server() -> Iterator[int]:
    """Reuse a running Piper server or own one for the voice worker's lifetime."""
    process: subprocess.Popen[bytes] | None = None
    with tempfile.TemporaryFile() as logs:
        try:
            with provider_attempt("piper", "tts", operation="startup"):
                port = server_port()
                fixed = bool(os.getenv("XUPON_PIPER_PORT", "").strip())
                root = Path(os.getenv("XUPON_ROOT") or Path.cwd()).resolve()
                model, voice = _configured_model(root)
                with httpx.Client(timeout=0.5, trust_env=False) as client:
                    running = _voice_at(client, port)
                    if not running or (not fixed and running != model.stem):
                        python = ensure_installed(root, model, voice)
                        if not fixed:
                            port = _free_port()
                        process = _start(root, port, python, model, logs)
                        _wait_ready(client, port, process, logs)
            yield port
        finally:
            if process is not None:
                _stop(process)
