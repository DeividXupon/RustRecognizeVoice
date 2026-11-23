"""Credenciais Google compartilhadas, renovadas fora do caminho de cada fala."""

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time

import google.auth
from google.auth.credentials import Credentials as GoogleCredentials
from google.auth.exceptions import DefaultCredentialsError
from google.auth.transport.requests import Request


class CloudAuthError(RuntimeError):
    """Erro público que nunca contém credenciais ou mensagens do provedor."""


def _load_adc(**kwargs):
    # WSL não é uma VM GCE. Sem ADC local, não gasta vários segundos sondando
    # o metadata server antes de usar o login gcloud já configurado.
    try:
        wsl = "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        wsl = False
    adc = Path(os.environ.get("CLOUDSDK_CONFIG", str(Path.home() / ".config/gcloud"))) / "application_default_credentials.json"
    if wsl and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not adc.is_file():
        raise DefaultCredentialsError("ADC local não configurado.")
    return google.auth.default(**kwargs)


class SharedGoogleCredentials(GoogleCredentials):
    """gRPC consulta o mesmo cache; streams abertos não dependem de token mutável."""

    def __init__(self, auth, quota_project=None):
        super().__init__()
        self.auth = auth
        self._quota_project_id = quota_project
        self.token = auth.access_token()

    def refresh(self, request):
        self.token = self.auth.access_token()

    def before_request(self, request, method, url, headers):
        self.apply(headers, token=self.auth.access_token())


def _token(value):
    if not isinstance(value, str) or not value or len(value) > 16384 or any(c.isspace() for c in value):
        raise CloudAuthError("Credencial Google inválida. Confira o login do gcloud no WSL.")
    return value


def _expiry(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value is None:
        # Credenciais sem expiração declarada são revalidadas conservadoramente.
        return time.time() + 300
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _gcloud_credentials():
    executable = shutil.which("gcloud")
    if executable is None:
        path = Path.home() / ".local/bin/gcloud"
        executable = str(path) if path.is_file() else None
    if executable is None:
        raise CloudAuthError("Instale o gcloud e execute gcloud auth login no WSL.")
    result = subprocess.run(
        [executable, "config", "config-helper", "--format=json(credential.access_token,credential.token_expiry)", "--quiet"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=15,
    )
    if result.returncode:
        raise CloudAuthError("O login Google está indisponível. Execute gcloud auth login no WSL.")
    credential = json.loads(result.stdout)["credential"]
    return _token(credential["access_token"]), _expiry(credential["token_expiry"])


class GoogleAuth:
    def __init__(self, *, clock=time.time, adc_loader=_load_adc,
                 cli_loader=_gcloud_credentials, refresh_margin=120):
        self.clock = clock
        self.adc_loader = adc_loader
        self.cli_loader = cli_loader
        self.refresh_margin = refresh_margin
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.thread = None
        self.credentials = None
        self.discovered = False
        self.source = "pending"
        self._value = None
        self.expires_at = 0.0
        self.last_error = ""

    def _refresh_locked(self):
        try:
            if not self.discovered:
                try:
                    self.credentials, _ = self.adc_loader(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                    self.source = "adc"
                except DefaultCredentialsError:
                    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
                        raise CloudAuthError("As credenciais ADC configuradas são inválidas. Confira GOOGLE_APPLICATION_CREDENTIALS.") from None
                    self.source = "gcloud"
                self.discovered = True
            if self.credentials is not None:
                request = Request()

                def bounded_request(*args, **kwargs):
                    kwargs["timeout"] = min(kwargs.get("timeout") or 10, 10)
                    return request(*args, **kwargs)

                self.credentials.refresh(bounded_request)
                value, expires_at = _token(self.credentials.token), _expiry(self.credentials.expiry)
            else:
                value, expires_at = self.cli_loader()
                value = _token(value)
            if expires_at <= self.clock() + 5:
                raise CloudAuthError("O token Google expirou. Confira o login do gcloud no WSL.")
            self._value, self.expires_at = value, expires_at
            self.last_error = ""
        except CloudAuthError:
            raise
        except Exception:
            raise CloudAuthError("Não foi possível renovar o login Google. Confira a conexão e o login no WSL.") from None

    def access_token(self):
        # O renovador pode estar na rede; um token ainda válido não espera seu lock.
        if not self.stopped.is_set() and self._value and self.expires_at > self.clock() + 5:
            self.warmup()
            return self._value
        with self.lock:
            if self.stopped.is_set():
                raise CloudAuthError("O cliente de autenticação Google foi encerrado.")
            if self._value is None or self.expires_at <= self.clock() + 5:
                self._refresh_locked()
            value = self._value
        self.warmup()
        return value

    async def token(self):
        # Cancelar a espera não cancela a renovação compartilhada de credenciais.
        return await asyncio.to_thread(self.access_token)

    def warmup(self):
        if self.stopped.is_set() or (self.thread and self.thread.is_alive()):
            return
        with self.lock:
            if self.stopped.is_set() or (self.thread and self.thread.is_alive()):
                return
            self.thread = threading.Thread(target=self._background, name="google-auth-refresh", daemon=True)
            self.thread.start()

    def _background(self):
        while not self.stopped.is_set():
            with self.lock:
                remaining = self.expires_at - self.clock()
                if remaining <= self.refresh_margin:
                    try:
                        self._refresh_locked()
                    except CloudAuthError as error:
                        self.last_error = str(error)
                        delay = 30
                    else:
                        delay = max(1, self.expires_at - self.clock() - self.refresh_margin)
                else:
                    delay = remaining - self.refresh_margin
            self.stopped.wait(min(delay, 300))

    def close(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=0.2)


_shared = None
_shared_lock = threading.Lock()


def get_google_auth():
    global _shared
    with _shared_lock:
        if _shared is None or _shared.stopped.is_set():
            _shared = GoogleAuth()
        return _shared
