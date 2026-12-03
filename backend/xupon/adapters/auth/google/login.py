"""Drive the Cloud SDK's remote browser authorization in a private installation directory."""

import os
import queue
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from xupon.adapters.auth.google.paths import private_adc_path
from xupon.adapters.auth.google.sdk import GoogleSdk, platform_archive
from xupon.features.dashboard.files import replace_files
from xupon.features.dashboard.settings import InputError


class GoogleLogin:
    """Own one expiring authorization process and only disclose its Google consent URL."""

    def __init__(self, root: Path) -> None:
        """Initialize an idle flow; its lifetime is bounded independently of browser requests."""
        self.process: subprocess.Popen[str] | None = None
        self.flow = ""
        self.temp: tempfile.TemporaryDirectory[str] | None = None
        self.timer: threading.Timer | None = None
        self.lock = threading.RLock()
        self.sdk = GoogleSdk(root)

    def close(self) -> None:
        """Reap an unfinished login and remove temporary credentials."""
        with self.lock:
            if self.timer:
                self.timer.cancel()
            if self.process:
                self.process.kill()
                self.process.wait()
                if self.process.stdin:
                    self.process.stdin.close()
                if self.process.stdout:
                    self.process.stdout.close()
                self.process = None
            if self.temp:
                self.temp.cleanup()
                self.temp = None
            self.flow = ""

    def expire(self, token: str) -> None:
        """Expire only the flow that created this timer."""
        with self.lock:
            if self.flow == token:
                self.close()

    def cancel(self, payload: dict[str, object]) -> None:
        """Cancel only the matching browser flow so another device can finish its own login."""
        with self.lock:
            if self.flow and self.flow == payload.get("flow"):
                self.close()

    def start(self) -> dict[str, str]:
        """Start Google authorization and wait a bounded time for the HTTPS consent link."""
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            raise InputError("locked")
        self.close()
        executable = self.sdk.lookup()
        if executable is None:
            raise InputError(
                "google_install_required"
                if platform_archive()
                else "google_unavailable"
            )
        command = [executable]
        python = {}
        if executable == str(self.sdk.executable):
            if self.sdk.entry_point is not None:
                # Invoke the bundled interpreter directly so the login owns the child process.
                command.extend(["-E", "-S", str(self.sdk.entry_point)])
            else:
                python["CLOUDSDK_PYTHON"] = sys.executable
        self.temp = tempfile.TemporaryDirectory()
        try:
            process = subprocess.Popen(
                [
                    *command,
                    "auth",
                    "application-default",
                    "login",
                    "--no-launch-browser",
                    "--disable-quota-project",
                ],
                env={
                    **os.environ,
                    **python,
                    "CLOUDSDK_CONFIG": self.temp.name,
                    "CLOUDSDK_CORE_DISABLE_PROMPTS": "false",
                },
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        except OSError as error:
            self.close()
            raise InputError("google_unavailable") from error
        self.process = process
        urls: queue.Queue[str] = queue.Queue()

        def read() -> None:
            """Drain SDK output privately, extracting only the first supported consent URL."""
            assert process.stdout is not None
            for line in process.stdout:
                match = re.search(
                    r"https://accounts\.google\.com/o/oauth2/[^\s]+", line
                )
                if match:
                    urls.put(match.group())
            urls.put("")

        threading.Thread(target=read, daemon=True).start()
        try:
            url = urls.get(timeout=20)
        except queue.Empty:
            url = ""
        if not url:
            self.close()
            raise InputError("google_failed")
        self.flow = secrets.token_urlsafe(24)
        self.timer = threading.Timer(300, self.expire, (self.flow,))
        self.timer.daemon = True
        self.timer.start()
        return {"url": url, "flow": self.flow}

    def finish(self, payload: dict[str, object]) -> None:
        """Consume a single authorization code, publishing local ADC only after success."""
        with self.lock:
            code = payload.get("code")
            if payload.get("flow") != self.flow or not self.process or not self.temp:
                raise InputError("google_expired")
            if not isinstance(code, str) or not re.fullmatch(r"[!-~]{1,2048}", code):
                raise InputError("google_failed")
            try:
                assert self.process.stdin is not None
                self.process.stdin.write(code + "\n")
                self.process.stdin.close()
                if self.process.wait(timeout=30):
                    raise InputError("google_failed")
                adc = private_adc_path()
                replace_files({adc: (Path(self.temp.name) / adc.name).read_bytes()})
            except (OSError, subprocess.TimeoutExpired) as error:
                raise InputError("google_failed") from error
            finally:
                self.close()
