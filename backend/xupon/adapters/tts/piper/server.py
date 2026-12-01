"""Manage the loopback Piper server for the selected voice worker."""

import os
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from xupon.bootstrap.regional import message
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.speech_output.ports import VoiceError

HOST = "127.0.0.1"
START_TIMEOUT_S = 20.0
DEFAULT_MODEL = "models/piper/pt_BR-cadu-medium.onnx"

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


def _ready(client: httpx.Client, port: int) -> bool:
    """Confirm the local endpoint has loaded a Piper voice before accepting synthesis."""
    try:
        body: object = (
            client.get(f"http://{HOST}:{port}/info").raise_for_status().json()
        )
    except (httpx.HTTPError, ValueError):
        return False
    voice = body.get("voice") if isinstance(body, dict) else None
    return isinstance(voice, dict) and bool(voice.get("name"))


def configured_model() -> Path:
    """Return the selected model path for a managed Piper instance."""
    return Path(os.getenv("XUPON_PIPER_MODEL", "").strip() or DEFAULT_MODEL)


def _start(root: Path, port: int) -> subprocess.Popen[bytes]:
    """Launch the installed engine and selected voice without inheriting the worker protocol."""
    python = (
        root
        / ".runtime/piper"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    model = root / configured_model().expanduser()
    if (
        not python.is_file()
        or not model.is_file()
        or not Path(f"{model}.json").is_file()
    ):
        raise VoiceError(message("tts.piper_install"))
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
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        raise VoiceError(message("tts.piper_start_failed", port=port)) from error


def _wait_ready(
    client: httpx.Client, port: int, process: subprocess.Popen[bytes]
) -> None:
    """Bound model startup and surface child exit before the worker reports readiness."""
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if (status := process.poll()) is not None:
            raise VoiceError(
                message("tts.piper_start_exited", port=port, status=status)
            )
        if _ready(client, port):
            return
        time.sleep(0.1)
    raise VoiceError(message("tts.piper_start_failed", port=port))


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
def piper_server() -> Iterator[None]:
    """Reuse a running Piper server or own one for the voice worker's lifetime."""
    process: subprocess.Popen[bytes] | None = None
    try:
        with provider_attempt("piper", "tts", operation="startup"):
            port = server_port()
            with httpx.Client(timeout=0.5, trust_env=False) as client:
                if not _ready(client, port):
                    root = Path(os.getenv("XUPON_ROOT") or Path.cwd()).resolve()
                    process = _start(root, port)
                    _wait_ready(client, port, process)
        yield
    finally:
        if process is not None:
            _stop(process)
