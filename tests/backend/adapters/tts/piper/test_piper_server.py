"""Exercise the production Piper process lifetime with a synthetic engine."""

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import httpx

from xupon.adapters.tts.piper.install import (
    engine_python,
    ensure_installed,
    voice_files,
)
from xupon.adapters.tts.piper.server import piper_server
from xupon.bootstrap.providers import Providers
from xupon.bootstrap.regional import message
from xupon.voice_interaction.speech_output.ports import VoiceError


def unused_port() -> int:
    """Ask the kernel for a free loopback port for an isolated test."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class PiperServerTests(unittest.TestCase):
    """Test startup, reuse and cleanup without downloading a voice."""

    def test_each_worker_mode_owns_and_releases_its_server(self) -> None:
        """Given an installed engine and no loopback listener,
        When the streaming or batch worker selects Piper,
        Then its server is ready before use, can be reused, and exits with its owner.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = root / "piper"
            engine.mkdir()
            (engine / "__init__.py").touch()
            (engine / "http_server.py").write_text(
                "import argparse\n"
                "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                "class Handler(BaseHTTPRequestHandler):\n"
                "    def do_GET(self):\n"
                "        self.send_response(200)\n"
                "        self.end_headers()\n"
                '        self.wfile.write(b\'{"voice":{"name":"fixture"}}\')\n'
                "args = argparse.ArgumentParser()\n"
                "args.add_argument('--host')\n"
                "args.add_argument('--port', type=int)\n"
                "args.add_argument('--model')\n"
                "options = args.parse_args()\n"
                "HTTPServer((options.host, options.port), Handler).serve_forever()\n",
                encoding="utf-8",
            )
            executable = engine_python(root)
            executable.parent.mkdir(parents=True)
            executable.touch()
            config = root / "config"
            config.mkdir()
            (config / "tts.json").write_text(
                '{"piper_voice":"pt_BR-jeff-medium"}', encoding="utf-8"
            )
            model = root / "models/piper/pt_BR-jeff-medium.onnx"
            model.parent.mkdir(parents=True)
            model.touch()
            Path(f"{model}.json").touch()
            start_process = subprocess.Popen

            def launch(argv: list[str], **options: object) -> subprocess.Popen[bytes]:
                """Use the test interpreter to run the synthetic installed service."""
                self.assertEqual(Path(argv[-1]), model.resolve())
                return start_process([sys.executable, *argv[1:]], **options)

            port = unused_port()
            endpoint = f"http://127.0.0.1:{port}/info"
            with (
                patch.dict(
                    os.environ,
                    {
                        "XUPON_ROOT": directory,
                        "XUPON_PIPER_PORT": str(port),
                        "XUPON_TTS_PROVIDER": "piper",
                        "XUPON_PIPER_MODEL": "",
                        "XUPON_PIPER_VOICE": "",
                    },
                ),
                patch(
                    "xupon.adapters.tts.piper.server.subprocess.Popen",
                    side_effect=launch,
                ) as started,
            ):
                for count, streaming in enumerate((False, True), start=1):
                    with self.subTest(streaming=streaming), ExitStack() as lifecycle:
                        providers = Providers.from_config()
                        voice = (
                            providers.synthesizer(streaming=True, lifecycle=lifecycle)
                            if streaming
                            else providers.synthesizer(
                                streaming=False, lifecycle=lifecycle
                            )
                        )
                        self.assertEqual(voice.provider, "piper")
                        with piper_server():
                            self.assertEqual(started.call_count, count)
                        self.assertEqual(
                            httpx.get(endpoint, timeout=1, trust_env=False).json()[
                                "voice"
                            ]["name"],
                            "fixture",
                        )
                    with self.assertRaises(httpx.ConnectError):
                        httpx.get(endpoint, timeout=1, trust_env=False)

    def test_missing_custom_model_explains_startup_failure(self) -> None:
        """Given a custom Piper override without a matching model file,
        When the worker starts,
        Then startup explains how to point the override at an installed voice.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                os.environ,
                {
                    "XUPON_ROOT": directory,
                    "XUPON_PIPER_PORT": str(unused_port()),
                    "XUPON_PIPER_MODEL": "missing.onnx",
                },
            ),
        ):
            with (
                self.assertRaisesRegex(
                    VoiceError, message("tts.piper_override_missing")
                ),
                piper_server(),
            ):
                self.fail("An absent Piper installation must not report readiness")

    def test_prepare_downloads_selected_voice_once_and_retries_failure(self) -> None:
        """Given a new installation without an engine or voice,
        When the first download fails and preparation is retried,
        Then Piper keeps the engine, finishes the selected voice and reuses both offline.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "models/piper/pt_BR-faber-medium.onnx"
            python = engine_python(root)

            def install(_root: Path, command: list[str]) -> None:
                """Create the synthetic interpreter when the environment is built."""
                if command[2] == "venv":
                    python.parent.mkdir(parents=True)
                    python.touch()

            def download(destination: Path, voice: str) -> None:
                """Create a complete synthetic voice after the retry."""
                self.assertEqual(voice, "pt_BR-faber-medium")
                destination.parent.mkdir(parents=True)
                for path in voice_files(destination):
                    path.touch()

            with (
                patch(
                    "xupon.adapters.tts.piper.install._install_command",
                    side_effect=install,
                ) as engine,
                patch(
                    "xupon.adapters.tts.piper.install._download_voice",
                    side_effect=OSError,
                ),
                self.assertRaisesRegex(VoiceError, message("tts.piper_install_failed")),
            ):
                ensure_installed(root, model, "pt_BR-faber-medium")
            self.assertEqual(engine.call_count, 2)

            with (
                patch("xupon.adapters.tts.piper.install._install_command") as engine,
                patch(
                    "xupon.adapters.tts.piper.install._download_voice",
                    side_effect=download,
                ) as voices,
            ):
                for _ in range(2):
                    self.assertEqual(
                        ensure_installed(root, model, "pt_BR-faber-medium"), python
                    )
                engine.assert_not_called()
                voices.assert_called_once_with(model, "pt_BR-faber-medium")
